"""Explicit single-card sessions. Compiling and inspecting a shot open no device."""

from __future__ import annotations

import copy
import tempfile
import threading
from functools import partial
from pathlib import Path

from ..._artifact_io import atomic_json
from ...backends.artiq_spectrum.validation_awg import validate_program
from ...backends.spectrum.dds import validate_square_program
from ...host_calls import HostCallSchedule, bound_calls
from .._cleanup import run_cleanup
from ..progress import RunProgress
from .awg import SpectrumRuntimeError
from .standalone_card import StandaloneSpcmCard


class StandaloneSpectrumSession:
    """Own one card and execute the compiled host point/shot order."""

    def __init__(self, lab, *, sdk=None):
        if lab.emulation or getattr(lab.backend, "name", lab.backend) != "spectrum":
            raise ValueError(
                "Standalone hardware sessions require a physical Spectrum lab"
            )
        self._config = copy.deepcopy(lab.setup.standalone_spectrum)
        self._hardware = sdk is None
        self._signal_map = copy.deepcopy(lab.signal_map.to_dict())
        address = getattr(lab.setup, "_spectrum_addresses", {}).get(
            self._config.card_name
        )
        self._adapter = StandaloneSpcmCard(
            self._config.card.serial_number, address=address, sdk=sdk
        )
        self._lock = threading.RLock()
        self._run_lock = threading.Lock()
        self._closed = False
        self._run_index = 0
        self.observed = None
        self.directory = None

    def open(self):
        with self._lock:
            if self._closed:
                raise SpectrumRuntimeError("The standalone Spectrum session is closed")
            if self.observed is not None:
                return self
            try:
                self.observed = self._adapter.inspect(self._config.contract)
                root = Path.cwd() / "output/hardware_sessions"
                root.mkdir(parents=True, exist_ok=True)
                self.directory = Path(tempfile.mkdtemp(prefix="sp_", dir=root))
            except BaseException as exc:
                run_cleanup([("Spectrum session", self.close)], primary_error=exc)
                raise
            return self

    def _programs(self, compiled, observed):
        contract = self._config.contract
        if compiled.provenance["backend"]["name"] != "spectrum":
            raise ValueError("A standalone session requires a spectrum artifact")
        source = compiled.setup.standalone_spectrum
        if (
            source is None
            or source.contract != contract
            or source.card_name != self._config.card_name
            or source.outputs != self._config.outputs
            or compiled.signal_map.to_dict() != self._signal_map
        ):
            raise ValueError(
                "Compiled Spectrum wiring or card differs from the connected lab"
            )
        programs = []
        for point in compiled.points:
            if (
                len(point.physical_events) != 1
                or point.physical_events[0].kind != "spectrum_shot"
            ):
                raise ValueError(
                    "A standalone point must contain exactly one complete card shot"
                )
            params = point.physical_events[0].params
            program = params["program"]
            if params["contract"] != contract or any(
                program["card_spec"].get(key) != value
                for key, value in contract.items()
            ):
                raise ValueError("Card program differs from the connected contract")
            if contract["mode"] == "awg":
                validate_program(program)
                memory = program["memory"]
                if (
                    memory["allocated_bytes"] > observed["memory_bytes"]
                    or memory["segment_slots"] > observed["max_segments"]
                    or len(program["steps"]) > observed["max_steps"]
                ):
                    raise SpectrumRuntimeError(
                        "AWG program exceeds physical card limits"
                    )
            else:
                validate_square_program(program)
                if program["command_count"] > observed["max_commands"]:
                    raise SpectrumRuntimeError(
                        "DDS program exceeds the physical command queue"
                    )
            programs.append(program)
        return programs

    def run(self, compiled, *, progress="auto"):
        """Run the card sequence and report completion after each confirmed shot."""
        if not self._run_lock.acquire(blocking=False):
            raise SpectrumRuntimeError("This session already has an active run")
        try:
            tracker = RunProgress(
                compiled,
                progress,
                execution_mode="hardware" if self._hardware else "injected_sdk",
            )
            try:
                return self._run(compiled, tracker)
            except BaseException as exc:
                run_cleanup(
                    [("display failed run", partial(tracker.fail, exc))],
                    primary_error=exc,
                )
                raise
        finally:
            self._run_lock.release()

    def _run(self, compiled, tracker):
        with self._lock:
            if self._closed or self.observed is None:
                raise SpectrumRuntimeError(
                    "The standalone Spectrum session is not connected"
                )
            tracker.stage("preflight")
            digest = compiled.sha256
            invoke = bound_calls(compiled)
            try:
                observed = self._adapter.inspect(self._config.contract)
            except BaseException as exc:
                run_cleanup([("Spectrum session", self.close)], primary_error=exc)
                raise
            programs = self._programs(compiled, observed)
            self._run_index += 1
            receipt_path = (
                self.directory / f"run_{self._run_index}" / "execution_receipt.json"
            )
            receipt_path.parent.mkdir()
            receipt = {
                "backend": "spectrum",
                "card": observed,
                "mode": self._config.card.mode,
                "clock_source": "internal",
                "trigger_source": "software",
                "execution_mode": "hardware" if self._hardware else "injected_sdk",
                "compiled_sha256": digest,
                "physical_acceptance": "not_verified",
                "measurement_data": None,
                "completed_shots": [],
            }
            awg = self._config.card.mode == "awg"
            resident = None
            receipt["status"] = "running"
            atomic_json(receipt_path, receipt)
            try:
                if invoke:
                    boundary = HostCallSchedule(
                        compiled.host_execution_plan,
                        [p.axis_indices for p in compiled.points],
                    ).dispatch(partial(tracker.call, invoke=invoke))
                    boundary()
                for point, shot in compiled.execution_order():
                    if invoke:
                        boundary(point, shot)
                    program = programs[point]
                    if not awg or program != resident:
                        tracker.stage("uploading", point, shot)
                        self._adapter.prepare_shot(self._config.contract, program)
                        resident = program if awg else None
                    samples = (
                        program["physical_duration_samples"]
                        if awg
                        else program["duration_samples"]
                    )
                    timeout = 5.0 + samples / self._config.card.sample_rate_hz
                    self._adapter.play_shot(
                        program,
                        timeout,
                        on_stage=partial(tracker.stage, point=point, shot=shot),
                    )
                    receipt["completed_shots"].append({"point": point, "shot": shot})
                    tracker.completed(point, shot)
            except BaseException as exc:
                # An interrupted shot may already have generated RF.
                receipt.update(
                    status="failed",
                    error=str(exc),
                    execution_state="unknown",
                    timing=tracker.timing(),
                )
                if notes := getattr(exc, "__notes__", None):
                    receipt["error_notes"] = list(notes)
                run_cleanup(
                    [
                        ("Spectrum session", self.close),
                        (
                            "partial shot receipt",
                            partial(atomic_json, receipt_path, receipt),
                        ),
                    ],
                    primary_error=exc,
                )
                raise
            tracker.stage("finishing")
            receipt.update(
                status="completed",
                hardware_executed=self._hardware,
                timing=tracker.timing(),
            )
            tracker.validate_receipt(receipt)
            atomic_json(receipt_path, receipt)
            tracker.finish(receipt)
            return receipt

    def close(self):
        with self._lock:
            if not self._closed:
                self._closed = True
                self._adapter.close()

    def __enter__(self):
        return self.open()

    def __exit__(self, exc_type, exc, tb):
        run_cleanup([("Spectrum session", self.close)], primary_error=exc)
