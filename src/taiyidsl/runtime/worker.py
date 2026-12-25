"""Private line-based host worker; imports drivers only after explicit connect."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import pprint
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .._artifact_io import atomic_json, canonical_bytes
from ..config.spectrum import EXTERNAL_REFERENCE, SETPOINTS_ONLY, hybrid_output_basis
from ..host_calls import HostCallSchedule, missing_binding_message
from ..sample_assets import expand_sample_manifest
from ._cleanup import run_cleanup
from .camera_binding import CAMERA_FAULT, CAMERA_PERMIT, bound_camera


class _CameraGate:
    """A single ready handshake and a worker-local fault check at shot boundaries."""

    def __init__(self, root, arm):
        self.root = root
        self.fault = root / CAMERA_FAULT
        self.permit = root / CAMERA_PERMIT
        self.arm = arm
        self.ready = False

    def after_initialize(self):
        if self.ready:
            raise RuntimeError("Repeated camera initialization")
        self.arm()
        permit = json.loads(self.permit.read_text(encoding="utf-8"))
        self.lease_s = permit["lease_s"]
        if (
            permit["run_id"] != self.root.name
            or not math.isfinite(self.lease_s)
            or self.lease_s <= 0
        ):
            raise RuntimeError("Invalid run-scoped camera permit")
        self.ready = True

    def check(self):
        if not self.ready:
            raise RuntimeError("Camera shot attempted before camera-ready handshake")
        try:
            record = json.loads(self.fault.read_text(encoding="utf-8"))
        except FileNotFoundError:
            pass
        else:
            if not isinstance(record, dict) or record.get("run_id") != self.root.name:
                raise RuntimeError("Invalid camera fault record for this run")
            raise RuntimeError(f"Camera stopped experiment: {record['error']}")
        try:
            modified = self.permit.stat().st_mtime
        except FileNotFoundError as error:
            raise RuntimeError("Camera run permit was revoked") from error
        if abs(time.time() - modified) > self.lease_s:
            raise RuntimeError("Camera run permit expired")


class ReceiptOnlyAdapter:
    """Bookkeep kernel submissions and completions without transporting frames."""

    def __init__(self, progress=None, card_points=(), camera=None):
        self.completed = []
        self.progress = progress
        self.card_points = card_points
        self.position = (None, None)
        self.camera = camera
        self.last_submitted = None

    def stage(self, name):
        if self.progress is not None:
            self.progress(name, *self.position)

    def before_shot(self, point, shot):
        self.position = (point, shot)
        if self.camera is not None:
            self.camera.check()
        self.stage("preparing" if point in self.card_points else "executing")

    def submitting(self, point):
        # A hybrid upload or card-ready wait can take place after before_shot.
        self.camera.check()
        if point != self.position[0]:
            raise RuntimeError("Submitted camera point differs from shot position")
        self.stage("shot_submitted")
        self.last_submitted = {"point": point, "shot": self.position[1]}

    def after_shot(self, point, shot):
        self.completed.append({"point": point, "shot": shot})
        if self.progress is not None:
            self.progress("shot_completed", point, shot)

    def finish(self):
        self.position = (None, None)
        self.stage("finishing")


def native_source_roots(plan):
    """Derive import roots only from source pins already declared by the user."""
    roots = []

    def visit(value):
        if isinstance(value, dict):
            if {"module", "path", "sha256"} <= value.keys():
                source = Path(value["path"]).resolve(strict=True)
                if hashlib.sha256(source.read_bytes()).hexdigest() != value["sha256"]:
                    raise ValueError(f"Native source changed: {value['module']}")
                depth = len(value["module"].split("."))
                root = source.parents[
                    depth - 1 if source.name != "__init__.py" else depth
                ]
                if str(root) not in roots:
                    roots.append(str(root))
            else:
                for child in value.values():
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(plan.get("metadata", {}).get("native_artiq", {}).get("package", {}))
    return roots


@contextmanager
def _loaded_program(source, plan):
    """Own only this generated module and import paths added by this load.

    Native modules remain registered: their classes and session objects can
    outlive a generated host program, and the loader verifies their identities.
    """
    roots = native_source_roots(plan)
    name = "_taiyidsl_session_" + uuid.uuid4().hex
    spec = importlib.util.spec_from_file_location(name, source)
    module = importlib.util.module_from_spec(spec)
    paths = []
    sys.modules[name] = module
    try:
        for source_root in reversed(roots):
            if source_root not in sys.path:
                sys.path.insert(0, source_root)
                paths.append(source_root)
        spec.loader.exec_module(module)
        yield module
    finally:
        if sys.modules.get(name) is module:
            del sys.modules[name]
        for owned in paths:
            for index, value in enumerate(sys.path):
                if value is owned:
                    del sys.path[index]
                    break


def _execution_policy(contract, group_basis):
    clock = contract.get("clock_policy", EXTERNAL_REFERENCE)
    return clock, hybrid_output_basis(clock, group_basis)


class Worker:
    def __init__(self, config, directory):
        self.config, self.directory = config, directory
        self.manager = None
        self.adapters = {}
        self.runner = None

    def connect(self):
        if self.manager is not None or self.adapters or self.runner is not None:
            raise RuntimeError("Worker is already connected")
        try:
            return self._connect()
        except BaseException as error:
            run_cleanup(
                [("partial worker connection", self.close)], primary_error=error
            )
            raise

    def _connect(self):
        from artiq.master.databases import DeviceDB
        from artiq.master.worker_db import DeviceManager

        from ..config.descriptor import resolve_device
        from .spectrum.awg import SpcmAdapter, SpectrumRunner, _check_clock
        from .spectrum.dds import SpcmDDSAdapter

        groups = (self.config.get("spectrum") or {}).get("groups", {})
        configure = self.config.get("configure_awg_clocks") is True
        if configure and (
            not groups
            or any(
                group.get("output_basis") != SETPOINTS_ONLY
                or card.get("mode", "awg") != "awg"
                or card.get("clock_policy", EXTERNAL_REFERENCE) != EXTERNAL_REFERENCE
                for group in groups.values()
                for card in group["cards"].values()
            )
        ):
            raise ValueError(
                "Clock setup requires external_reference AWGs with setpoints_only"
            )
        device_file = self.directory / "device_db_snapshot.py"
        device_file.write_text(
            "device_db = " + pprint.pformat(self.config["device_db"]) + "\n",
            encoding="utf-8",
        )
        self.manager = DeviceManager(DeviceDB(str(device_file)))
        core = self.manager.get("core")
        core_record = resolve_device(self.config["device_db"], "core")[1]
        if core_record["arguments"].get("host") is None:
            raise ValueError("Hardware connection requires a real ARTIQ core host")
        core.comm.check_system_info()
        observed = {}
        for group in groups.values():
            for uid, contract in group["cards"].items():
                adapter_type = (
                    SpcmDDSAdapter
                    if contract.get("mode", "awg") == "dds"
                    else SpcmAdapter
                )
                adapter = adapter_type(
                    contract["serial_number"],
                    address=self.config["addresses"].get(uid),
                )
                self.adapters[uid] = adapter
                actual = adapter.probe()
                for key in ("model", "serial_number"):
                    if str(actual[key]) != str(contract[key]):
                        raise ValueError(f"{uid}: connected {key} differs from spec_db")
                if actual["is_demo"]:
                    raise ValueError(f"{uid}: a physical Spectrum card is required")
                if not configure:
                    _check_clock(uid, contract, actual)
                elif not actual["sequence_available"]:
                    raise ValueError(f"{uid}: AWG sequence mode unavailable")
                if contract.get("mode", "awg") == "dds" and (
                    not actual.get("dds_available")
                    or not actual.get("dds20_available")
                    or actual.get("num_cores") != 21
                    or actual.get("max_commands", 0) < 4096
                ):
                    raise ValueError(f"{uid}: native DDS20 topology/capacity required")
                observed[uid] = actual
        if configure:
            # Check all identities before any writes. Keep the same handles
            # through playback: reopening a card can restore internal PLL.
            contracts = {
                uid: card
                for group in groups.values()
                for uid, card in group["cards"].items()
            }
            for uid, contract in contracts.items():
                actual = observed[uid]
                if (
                    actual["clock_mode"] != EXTERNAL_REFERENCE
                    or actual["reference_clock_hz"] != contract["reference_clock_hz"]
                    or actual["sample_rate_hz"] != contract["sample_rate_hz"]
                ):
                    self.adapters[uid].configure_for_calibration(contract)
            for uid, contract in contracts.items():
                observed[uid] = self.adapters[uid].probe()
                _check_clock(uid, contract, observed[uid])
        self.runner = SpectrumRunner(self.adapters)
        return {
            "connected": True,
            "hardware_executed": False,
            "cards": observed,
        }

    def run(self, directory, callback=None, progress=None, *, camera=None, arm=None):
        try:
            return self._run(directory, callback, progress, camera, arm)
        except BaseException as error:
            if self.runner is not None:
                run_cleanup(
                    [("abort Spectrum execution", self.runner.abort)],
                    primary_error=error,
                )
            raise

    def _run(self, directory, callback, progress, camera, arm):
        if progress is not None:
            progress("preflight")
        root = Path(directory).resolve(strict=True)
        source = root / "experiment.py"
        plan = json.loads((root / "compiled.json").read_text(encoding="utf-8"))
        host_plan = plan.get("host_execution_plan", {})
        if host_plan.get("calls") and callback is None:
            raise ValueError(missing_binding_message(host_plan["calls"][0]))
        # A worker may receive a disk export independently of the host API.
        plans = plan.get("metadata", {}).get("camera_plans", {})
        name = bound_camera(
            plans,
            {} if camera is None else {camera["name"]: camera},
            (
                (event["kind"], event.get("params", {}))
                for point in plan["points"]
                for event in point["logical_events"]
            ),
        )
        gate = None
        if name is not None:
            digest = hashlib.sha256(canonical_bytes(plans[name])).hexdigest()
            if not callable(arm) or digest != camera.get("plan_sha256"):
                raise ValueError("Camera ready binding or compiled plan digest differs")
            gate = _CameraGate(root, arm)
        from artiq.language.environment import ProcessArgumentManager

        from .spectrum.awg import _preflight_contract, _validate_calibration

        manifest = expand_sample_manifest(
            json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        )
        # Check all cards and their declared calibration policy before any generated
        # initialization kernel, upload or native build can run.
        policies = {
            uid: _execution_policy(contract, group.get("output_basis"))
            for group in (self.config.get("spectrum") or {}).get("groups", {}).values()
            for uid, contract in group["cards"].items()
        }
        for point in manifest.get("points", []):
            for group in point.get("groups", []):
                for uid, card in group["cards"].items():
                    contract = card["contract"]
                    if _execution_policy(
                        contract, contract.get("output_basis")
                    ) != policies.get(uid):
                        raise ValueError(
                            f"{uid}: compiled clock/output policy differs "
                            "from connected setup"
                        )
                    adapter = self.adapters[uid]
                    observed = adapter.probe()
                    _preflight_contract(
                        uid, card["contract"], card["program"], observed
                    )
                    _validate_calibration(
                        uid,
                        card["contract"],
                        observed,
                        group["calibration"],
                        card["program"],
                    )
        # Preserve import-origin validation in the generated loader. Supplying
        # the declared roots makes existing packages importable without asking
        # the experiment author to manipulate sys.path in every notebook.
        with _loaded_program(source, plan) as module:
            arguments = ProcessArgumentManager({})
            experiment = module.GeneratedExperiment((self.manager, None, arguments, {}))
            arguments.check_unprocessed_arguments()
            card_points = {
                item["index"]
                for item in manifest.get("points", [])
                if item.get("groups")
            }
            result_adapter = ReceiptOnlyAdapter(progress, card_points, gate)
            experiment.result_adapter = result_adapter
            if progress is not None or gate is not None:
                # Wrap the host's invocation, keeping the original bound kernel
                # (including its ARTIQ compilation/submission path) intact.
                initialize = experiment.initialize_devices

                def initialize_devices():
                    if progress is not None:
                        progress("initializing")
                    result = initialize()
                    if gate is not None:
                        gate.after_initialize()
                    return result

                experiment.initialize_devices = initialize_devices
            if gate is not None:
                execute_point = experiment._execute_point

                def submit_camera_point(point):
                    result_adapter.submitting(point)
                    return execute_point(point)

                experiment._execute_point = submit_camera_point
            if host_plan.get("calls"):
                experiment._taiyi_host_call = HostCallSchedule(
                    host_plan, [p["axis_indices"] for p in plan["points"]]
                ).dispatch(callback)
            if (
                manifest.get("backend") == "artiq_spectrum"
                or "points" in manifest
                and any(p.get("groups") for p in manifest["points"])
            ):
                experiment.spectrum_runner = self.runner
            if self.runner is not None and progress is not None:
                self.runner.on_stage = result_adapter.stage
            try:
                experiment.run()
            except BaseException as error:
                if progress is not None or host_plan.get("calls") or gate is not None:
                    receipt = {
                        "status": "failed",
                        "completed_shots": result_adapter.completed,
                        "error": str(error),
                        "physical_acceptance": "not_verified",
                    }
                    if gate is not None:
                        receipt["last_submitted_shot"] = result_adapter.last_submitted
                    run_cleanup(
                        [
                            (
                                "write partial run receipt",
                                lambda: atomic_json(
                                    root / "execution_receipt.json", receipt
                                ),
                            )
                        ],
                        primary_error=error,
                    )
                raise
            finally:
                if self.runner is not None and progress is not None:
                    self.runner.on_stage = None
            receipt = {
                "status": "completed",
                "execution_mode": "hardware",
                "hardware_executed": True,
                "physical_acceptance": "not_verified",
                "measurement_data": None,
                "completed_shots": result_adapter.completed,
                "spectrum_receipts": getattr(experiment, "spectrum_receipts", []),
            }
            if gate is not None:
                receipt["last_submitted_shot"] = result_adapter.last_submitted
            return receipt

    def close(self):
        runner, self.runner = self.runner, None
        adapters, self.adapters = self.adapters, {}
        manager, self.manager = self.manager, None
        actions = []
        if runner is not None:
            actions.append(("invalidate Spectrum runner", runner.invalidate))
        actions.extend(
            (f"close Spectrum adapter {name}", adapter.close)
            for name, adapter in adapters.items()
        )
        if manager is not None:
            actions.append(("close ARTIQ devices", manager.close_devices))
        run_cleanup(actions)
