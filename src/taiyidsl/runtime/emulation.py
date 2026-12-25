"""Offline replay of a compiled execution order, not a device simulation."""

from __future__ import annotations

import threading

from .._artifact_io import atomic_json
from ..dsl.camera import camera_profile
from ..host_plan import execution_order
from ._session import Session
from .progress import RunProgress


class EmulatedSession(Session):
    """Walk shots and record intent without running kernels, callbacks or SDKs."""

    def __init__(self, lab):
        super().__init__(lab)
        self._closed = False
        self._run_lock = threading.Lock()
        self._camera = None
        self.observed = {
            "execution_mode": "emulation",
            "hardware_executed": False,
            "connected": False,
            "cards": {},
        }
        self._start_session()

    def connect_camera(self, name, *, profile, client=None):
        """Optionally check a virtual camera binding. Never contact a client."""
        if self._closed:
            raise RuntimeError("Session is closed")
        if client is not None:
            raise ValueError("An emulated session does not use camera clients")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Expected a logical camera name")
        self._camera = (name, camera_profile(profile))

    def run(self, compiled, *, progress="auto", cameras=None):
        """Simulate shot order only. Frame counts are planned, never observed."""
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("This session already has an active run")
        try:
            if self._closed:
                raise RuntimeError("Session is closed")
            digest = compiled.sha256
            backend = getattr(self.lab.backend, "name", self.lab.backend)
            setup = compiled.metadata.get("device_setup", {})
            if (
                compiled.provenance["backend"]["name"] != backend
                or setup.get("descriptor")
                != getattr(self.lab.setup, "_descriptor", None)
                or setup.get("databases")
                != getattr(self.lab.setup, "_database_sources", None)
                or self.lab.signal_map.to_dict() != compiled.signal_map.to_dict()
            ):
                raise ValueError("Compiled setup differs from the emulated lab")
            if cameras:
                raise ValueError("An emulated session does not use camera clients")
            plans = compiled.metadata.get("camera_plans", {})
            if plans and self._camera is not None:
                name, profile = self._camera
                if name not in plans or profile != plans[name]["profile"]:
                    raise ValueError("Virtual camera differs from the compiled plan")
            directory, identity = self._new_run()
            tracker = RunProgress(compiled, progress, execution_mode="emulation")
            try:
                for point, shot in execution_order(compiled.host_execution_plan):
                    tracker.completed(point, shot)
                receipt = {
                    **identity,
                    "experiment": compiled.name,
                    "compiled_sha256": digest,
                    "status": "completed",
                    "execution_mode": "emulation",
                    "hardware_executed": False,
                    "hardware_status": "not_run",
                    "physical_acceptance": "not_verified",
                    "measurement_data": None,
                    "completed_shots": tracker.confirmed_shots(),
                    "skipped_host_calls": sum(c["count"] for c in tracker.calls),
                    "camera_plans": {
                        name: {
                            k: plan[k]
                            for k in ("total_frames", "total_images", "total_clear")
                        }
                        for name, plan in plans.items()
                    },
                    "timing": tracker.timing(),
                }
                atomic_json(directory / "execution_receipt.json", receipt)
                tracker.finish(receipt)
                return receipt
            except BaseException as error:
                tracker.fail(error)
                raise
        finally:
            self._run_lock.release()

    def close(self):
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("Cannot close a session during a run")
        try:
            self._closed = True
        finally:
            self._run_lock.release()

    def __enter__(self):
        if self._closed:
            raise RuntimeError("Session is closed")
        return self

    def __exit__(self, *exc):
        self.close()
