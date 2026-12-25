"""Explicit hardware sessions hosted by the separate ARTIQ Python process."""

from __future__ import annotations

import copy
import hashlib
import json
import queue
import subprocess
import threading
import uuid
from functools import partial
from pathlib import Path

from .._artifact_io import atomic_json, canonical_bytes
from ..dsl.camera import camera_profile
from ..host_calls import bound_calls
from . import worker_env
from ._cleanup import run_cleanup
from .camera_binding import bound_camera
from .camera_client import ConnectedCamera, ImageCapClient
from .host_call_protocol import receive_run, send_message
from .progress import RunProgress


def _stop_process(process, *, force):
    """Finish or kill the worker before closing its pipes."""
    try:
        if process.poll() is not None:
            return
        if not force:
            try:
                process.stdin.write('{"command":"close"}\n')
                process.stdin.flush()
                process.wait(timeout=10)
                return
            except (OSError, subprocess.TimeoutExpired):
                pass
        try:
            process.terminate()
            process.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()
            process.wait(timeout=10)
    except BaseException as error:
        run_cleanup(
            [
                ("kill ARTIQ worker", process.kill),
                ("wait for ARTIQ worker", lambda: process.wait(timeout=10)),
            ],
            primary_error=error,
        )
        raise


class HardwareSession:
    """Own connections and execution receipts; never synthesize detector data.

    Constructed through LabConfig.connect(), after the emulation guard.  Native
    dependencies and spcm must be installed in the selected ARTIQ environment.
    A connected session is exclusive: it must not share the core or cards with
    another experiment runner.
    """

    def __init__(self, lab, *, configure_awg_clocks=False):
        if lab.emulation:
            raise RuntimeError("HardwareSession is unavailable in emulation mode")
        if not hasattr(lab.setup, "_device_db"):
            raise ValueError("Hardware sessions require a database-backed DeviceSetup")
        self._configure_awg_clocks = configure_awg_clocks
        self.lab = copy.copy(lab)
        self.lab.setup = copy.deepcopy(lab.setup)
        self.lab.signal_map = copy.deepcopy(lab.signal_map)
        # Qubit values contain immutable MappingProxyType fields; use their
        # explicit serialization snapshot rather than pickle-based deepcopy.
        self.lab.qubits = tuple(qubit.snapshot() for qubit in lab.qubits)
        self._process = None
        self._messages = queue.Queue()
        self._stderr = None
        self._reader = None
        self._run_lock = threading.Lock()
        self._camera = None
        self.directory = None
        self.observed = None

    def _read_message(self, timeout):
        try:
            line = self._messages.get(timeout=timeout)
        except queue.Empty as exc:
            raise TimeoutError(
                "ARTIQ worker did not respond; execution state is unknown"
            ) from exc
        if not line:
            raise RuntimeError(
                f"ARTIQ worker exited; execution state is unknown. "
                f"See {self.directory / 'worker.log'}"
            )
        return json.loads(line)

    def _receive(self, timeout):
        try:
            response = self._read_message(timeout)
            if not response.get("ok"):
                raise RuntimeError(response.get("error", "Hardware worker failed"))
            return response["result"]
        except BaseException as error:
            run_cleanup(
                [("failed hardware session", lambda: self.close(force=True))],
                primary_error=error,
            )
            raise

    def open(self):
        if self._process is not None:
            return self
        root = Path.cwd()
        command, environment = worker_env.launch(
            self.lab.artiq_python,
            spectrum=self.lab.setup.spectrum is not None,
            mode="serve",
        )
        self.directory = root / "output/hardware_sessions" / uuid.uuid4().hex
        self.directory.mkdir(parents=True)
        setup = self.lab.setup
        request = {
            "device_db": setup._device_db,
            "spectrum": setup.spectrum.to_dict()
            if setup.spectrum is not None
            else None,
            "addresses": setup._spectrum_addresses,
        }
        if self._configure_awg_clocks:
            request["configure_awg_clocks"] = True
        config = self.directory / "connection.json"
        config.write_text(json.dumps(request, indent=2), encoding="utf-8")
        self._stderr = (self.directory / "worker.log").open("w", encoding="utf-8")
        try:
            self._process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=self._stderr,
                text=True,
                encoding="utf-8",
                env=environment,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )

            process = self._process
            messages = self._messages = queue.Queue()

            def receive_lines():
                try:
                    for line in process.stdout:
                        messages.put(line)
                except (OSError, ValueError):
                    # Closing a failed worker can also close a pending read.
                    pass
                finally:
                    messages.put("")

            self._reader = threading.Thread(target=receive_lines, daemon=True)
            self._reader.start()
            report = self._receive(60)
            worker_env.verify(report)
            (self.directory / "worker_environment.json").write_text(
                json.dumps(report, indent=2), encoding="utf-8"
            )
            process.stdin.write(
                json.dumps({"command": "connect", "config": str(config)}) + "\n"
            )
            process.stdin.flush()
            self.observed = self._receive(60)
        except BaseException as error:
            run_cleanup(
                [("failed hardware session", lambda: self.close(force=True))],
                primary_error=error,
            )
            raise
        return self

    def connect_camera(self, name, *, profile, client=None):
        """Reserve and configure a QuestMOT camera, without starting a capture."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Expected a logical camera name")
        if client is None:
            client = ImageCapClient.local_service()
        if not isinstance(client, ImageCapClient) or isinstance(
            client, ConnectedCamera
        ):
            raise TypeError("Pass an unbound ImageCapClient")
        profile = camera_profile(profile)
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("This session already has an active operation")
        try:
            if self._process is None or self._process.poll() is not None:
                raise RuntimeError("Session is not connected")
            if self._camera is not None:
                raise RuntimeError(
                    "Disconnect the current camera before connecting another"
                )
            handle = ConnectedCamera(self, name, client)
            try:
                handle._open(profile)
            except BaseException as error:
                # A lost HTTP reply may have left an actual reservation. Its
                # private key cannot release another client's camera.
                run_cleanup(
                    [("release camera reservation", handle._close)], primary_error=error
                )
                raise
            self._camera = handle
            return handle
        finally:
            self._run_lock.release()

    def _release_camera(self):
        handle, self._camera = self._camera, None
        if handle is not None:
            handle._close()

    def _disconnect_camera(self, handle):
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("Cannot disconnect a camera during a run")
        try:
            if self._camera is handle:
                self._release_camera()
        finally:
            self._run_lock.release()

    def run(self, compiled, *, progress="auto", cameras=None):
        """Execute a plan, optionally binding its declared camera to a capture service.

        Camera runs wait for readiness after initialization and for the archival
        receipt at the end. Frame transmission does not gate individual shots.
        """
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("This session already has an active run")
        try:
            if self._process is None or self._process.poll() is not None:
                raise RuntimeError("Session is not connected")
            tracker = RunProgress(
                compiled,
                progress,
                execution_mode=(self.observed or {}).get("execution_mode", "hardware"),
            )
            try:
                return self._run(compiled, tracker, cameras)
            except BaseException as error:
                run_cleanup(
                    [("display failed run", partial(tracker.fail, error))],
                    primary_error=error,
                )
                raise
        finally:
            self._run_lock.release()

    def _run(self, compiled, tracker, cameras):
        tracker.stage("preflight")
        compiled.assert_integrity()
        invoke = bound_calls(compiled)
        authoring = compiled.metadata.get("device_setup", {})
        if (
            authoring.get("descriptor") != self.lab.setup._descriptor
            or authoring.get("databases") != self.lab.setup._database_sources
        ):
            raise ValueError("Compiled setup differs from the connected configuration")
        plans = compiled.metadata.get("camera_plans", {})
        handle = self._camera
        if cameras is None:
            cameras = {handle.name: handle} if handle and handle.name in plans else {}
        camera_name = bound_camera(
            plans,
            cameras,
            (
                (event.kind, event.params)
                for point in compiled.points
                for event in point.logical_events
            ),
        )
        if camera_name is not None:
            selected = cameras[camera_name]
            if (
                isinstance(selected, ConnectedCamera) or handle is not None
            ) and selected is not handle:
                raise ValueError("Camera handle is not bound to this hardware session")
        export = self.directory / f"run_{uuid.uuid4().hex}"
        tracker.stage("exporting")
        compiled.export(export)
        receipt_path = export / "execution_receipt.json"
        capture = None
        if camera_name is not None:
            from .camera_client import CameraRun

            capture = CameraRun(compiled, cameras, export.name, export)
        submitted = False
        hardware_complete = False
        try:
            request = {
                "command": "run",
                "directory": str(export),
                "run_id": export.name,
                "host_calls": invoke is not None,
            }
            if capture is not None:
                tracker.stage("camera_preparing")
                capture.prepare()
                request["camera"] = {
                    "name": camera_name,
                    "plan_sha256": hashlib.sha256(
                        canonical_bytes(compiled.camera_plan(camera_name))
                    ).hexdigest(),
                }
            submitted = True
            send_message(self._process.stdin, request)
            # Long experiments intentionally have no arbitrary timeout.
            response = receive_run(
                export.name,
                compiled,
                invoke,
                self._read_message,
                self._process.stdin,
                tracker,
                camera=capture,
            )
            if not response.get("ok"):
                raise RuntimeError(response.get("error", "Hardware worker failed"))
            result = response["result"]
            tracker.validate_receipt(result)
            hardware_complete = True
            if capture is not None:
                result["hardware_status"] = "completed"
                result["run_id"] = export.name
                # Preserve the verified hardware outcome across slow or failed I/O.
                atomic_json(receipt_path, {**result, "status": "awaiting_camera"})
                tracker.stage("camera_draining")
                result["camera_receipt"] = capture.finish()
        except BaseException as error:
            reason = str(error)
            capture_failure = {"status": "unknown", "run_id": export.name}

            def stop_capture():
                nonlocal capture_failure
                capture_failure = capture.abort(reason)

            def record_failure():
                confirmed = tracker.confirmed_shots()
                if receipt_path.is_file():
                    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
                    recorded = receipt["completed_shots"]
                    if recorded[: len(confirmed)] != confirmed:
                        raise RuntimeError(
                            "Worker partial receipt differs from progress"
                        )
                    for key in recorded[len(confirmed) :]:
                        tracker.completed(key["point"], key["shot"])
                else:
                    receipt = {
                        "status": "failed",
                        "error": reason,
                        "completed_shots": confirmed,
                        "execution_state": "unknown",
                        "physical_acceptance": "not_verified",
                    }
                receipt["execution_mode"] = (self.observed or {}).get(
                    "execution_mode", "hardware"
                )
                if receipt["execution_mode"] != "hardware":
                    receipt["hardware_executed"] = False
                if capture is not None:
                    if hardware_complete:
                        hardware = "completed"
                    elif not submitted:
                        hardware = "not_started"
                        receipt["execution_state"] = "not_started"
                        receipt["hardware_executed"] = False
                    elif receipt.get("execution_state") == "unknown":
                        hardware = "unknown"
                    else:
                        hardware = "failed"
                    receipt.update(
                        run_id=export.name,
                        status="failed",
                        error=reason,
                        hardware_status=hardware,
                        camera_receipt=capture_failure,
                    )
                    receipt.setdefault("last_submitted_shot", tracker.last_submitted)
                receipt["timing"] = tracker.timing()
                atomic_json(receipt_path, receipt)

            cleanup = []
            if submitted and not hardware_complete:
                cleanup.append(
                    ("failed hardware session", lambda: self._close_worker(force=True))
                )
            if capture is not None:
                cleanup.append(("abort and drain camera", stop_capture))
            if submitted and not hardware_complete:
                cleanup.append(("release session camera", self._release_camera))
            cleanup.append(("partial execution receipt", record_failure))
            run_cleanup(cleanup, primary_error=error)
            raise
        result["timing"] = tracker.timing()
        atomic_json(receipt_path, result)
        tracker.finish(result)
        return result

    def close(self, *, force=False):
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError(
                "Cannot close a hardware session during an active operation"
            )
        try:
            run_cleanup(
                [
                    ("hardware worker", lambda: self._close_worker(force=force)),
                    ("session camera", self._release_camera),
                ]
            )
        finally:
            self._run_lock.release()

    def _close_worker(self, *, force):
        process, self._process = self._process, None
        stderr, self._stderr = self._stderr, None
        reader, self._reader = self._reader, None
        actions = []
        if process is not None:
            actions.append(
                ("stop ARTIQ worker", lambda: _stop_process(process, force=force))
            )
            for name, stream in (("stdin", process.stdin), ("stdout", process.stdout)):
                if stream is not None:
                    actions.append((f"close worker {name}", stream.close))
        if reader is not None:
            actions.append(("join worker reader", lambda: reader.join(timeout=1)))
        if stderr is not None:
            actions.append(("close worker log", stderr.close))
        run_cleanup(actions)

    def __enter__(self):
        return self.open()

    def __exit__(self, exc_type, exc, tb):
        run_cleanup([("hardware session", self.close)], primary_error=exc)
