"""Exercise the real camera/run pipe protocol against an isolated fake TTL core."""

import json
import os
import threading
import time

import pytest

from examples.host_call_demo import demo_lab, demo_session
from taiyidsl import Experiment, Qubit, us
from taiyidsl._artifact_io import atomic_json
from taiyidsl.runtime import camera_client
from taiyidsl.runtime.worker import Worker, _CameraGate


def experiment(before=None):
    q = Qubit("q0")
    exp = Experiment("camera_worker", [q])
    camera = exp.camera(
        "science",
        signal=q.readout,
        width=8 * us,
        profile={
            "exposure_control": "fixed",
            "exposure_s": 0.001,
            "trigger_polarity": "positive",
        },
    )
    with exp.average(2):
        if before is not None:
            exp.call(before)
        with exp.realtime():
            camera.imagetrig("atoms")
    return exp


class CaptureProbe:
    """Keep frame zero in transit until both kernels have actually run."""

    def __init__(self, fault):
        self.fault = fault
        self.events = []
        self.frames_received = 0

    def bind(self, compiled, cameras, run_id, directory):
        self.directory = directory
        self.run_id = run_id
        self.worker_log = directory.parent / "worker.log"
        return self

    def prepare(self):
        self.events.append("prepare")
        assert "initialize_devices" not in self.worker_log.read_text(encoding="utf-8")
        if self.fault == "prepare":
            raise RuntimeError("camera configuration failed")

    def arm(self):
        self.events.append("arm")
        log = self.worker_log.read_text(encoding="utf-8")
        assert "initialize_devices" in log
        assert "kernel_0" not in log
        if self.fault == "arm":
            raise RuntimeError("camera arm failed")
        atomic_json(
            self.directory / "camera_permit.json",
            {
                "run_id": self.run_id,
                "lease_s": 30,
            },
        )

    def progress(self, point, shot, count):
        self.events.append((point, shot, count))
        assert self.frames_received == 0

    def finish(self):
        self.events.append("finish")
        # Progress delivery on the command pipe is independent of frame delivery.
        assert (
            self.worker_log.read_text(encoding="utf-8").splitlines().count("kernel_0")
            == 2
        )
        assert self.frames_received == 0
        self.frames_received = 2
        if self.fault == "finish":
            raise RuntimeError("archive offline")
        return {"status": "complete", "received": 2}

    def abort(self, error):
        self.events.append("abort")
        return {"status": "aborted", "error": error}


@pytest.mark.parametrize("fault", [None, "prepare", "arm", "second_shot", "finish"])
def test_camera_handshake_async_submission_and_archival_failure(
    tmp_path,
    monkeypatch,
    fault,
):
    monkeypatch.chdir(tmp_path)
    probe = CaptureProbe(fault)
    monkeypatch.setattr(camera_client, "CameraRun", probe.bind)
    shot_entries = []

    def before():
        if fault == "second_shot" and shot_entries:
            atomic_json(
                probe.directory / "camera_fault.json",
                {"run_id": probe.run_id, "error": "buffer overflow"},
            )
        shot_entries.append(1)

    lab = demo_lab()
    compiled = lab.compile(experiment(before))
    expected = {None: 2, "prepare": 0, "arm": 0, "second_shot": 1, "finish": 2}[fault]
    with demo_session(lab) as session:
        if fault is None:
            returned = session.run(compiled, cameras={"science": object()})
        else:
            with pytest.raises(
                RuntimeError,
                match={
                    "prepare": "configuration failed",
                    "arm": "camera arm failed",
                    "second_shot": "buffer overflow",
                    "finish": "archive offline",
                }[fault],
            ):
                session.run(compiled, cameras={"science": object()})
    receipt = json.loads(
        (probe.directory / "execution_receipt.json").read_text(encoding="utf-8")
    )
    assert receipt["completed_shots"] == [
        {"point": 0, "shot": shot} for shot in range(expected)
    ]
    assert (
        probe.worker_log.read_text(encoding="utf-8").splitlines().count("kernel_0")
        == expected
    )
    assert receipt["last_submitted_shot"] == (
        {"point": 0, "shot": expected - 1} if expected else None
    )
    assert (
        receipt["hardware_status"]
        == {
            None: "completed",
            "finish": "completed",
            "prepare": "not_started",
            "arm": "failed",
            "second_shot": "failed",
        }[fault]
    )
    assert receipt["run_id"] == probe.run_id
    if fault == "prepare":
        assert receipt["execution_state"] == "not_started"
        assert receipt["hardware_executed"] is False
    if fault is None:
        assert receipt == returned
        assert probe.events == [
            "prepare",
            "arm",
            (0, 0, 0),
            (0, 0, 1),
            (0, 1, 1),
            (0, 1, 2),
            "finish",
        ]
        assert receipt["camera_receipt"]["status"] == "complete"
    else:
        assert receipt["status"] == "failed"
        assert receipt["camera_receipt"]["status"] == "aborted"


def test_camera_binding_checked_before_any_kernel(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    lab = demo_lab()
    compiled = lab.compile(experiment())
    with demo_session(lab) as session:
        for bindings in [None, {"wrong": object()}]:
            with pytest.raises(ValueError, match="binding differs"):
                session.run(compiled, cameras=bindings)
        assert not list(session.directory.glob("run_*"))
        assert "initialize_devices" not in (session.directory / "worker.log").read_text(
            encoding="utf-8"
        )

    export = tmp_path / "export"
    compiled.export(export)
    worker = Worker({}, tmp_path)
    with pytest.raises(ValueError, match="binding differs"):
        worker.run(export)
    with pytest.raises(ValueError, match="digest differs"):
        worker.run(export, camera={"name": "science"}, arm=lambda: None)

    # A named camera never authorizes another detector acquisition, even for
    # someone who sends an export straight to the worker.
    path = export / "compiled.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["points"][0]["logical_events"].append({"kind": "acquire", "params": {}})
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="no detector adapter"):
        worker.run(export, camera={"name": "science"}, arm=lambda: None)


@pytest.mark.parametrize("can_write_fault", [True, False])
def test_status_failure_stops_worker_even_while_host_callback_is_blocked(
    tmp_path,
    monkeypatch,
    can_write_fault,
):
    """The health channel does not depend on the cell renderer or run reader."""
    monkeypatch.chdir(tmp_path)
    disconnect = threading.Event()
    if not can_write_fault:

        def no_fault_record(path, payload):
            if path.name == "camera_fault.json":
                raise OSError("local storage full")
            return atomic_json(path, payload)

        monkeypatch.setattr(camera_client, "atomic_json", no_fault_record)

    class Client:
        def prepare(self, run_id, plan):
            self.run_id = run_id
            self.phase = "prepared"
            return {"run_id": run_id, "status": self.phase}

        def arm(self, run_id):
            self.phase = "armed"
            return {"run_id": run_id, "status": self.phase, "readback": {"sdk": "fake"}}

        def status(self, run_id):
            if disconnect.is_set():
                raise ConnectionError("movie server disconnected")
            return {"run_id": run_id, "status": "armed"}

        def progress(self, run_id, state):
            return {"run_id": run_id, "status": self.phase}

        def abort(self, run_id, reason):
            return {"status": "aborted", "run_id": run_id, "error": reason}

    client = Client()
    lab = demo_lab()
    entries = []
    with demo_session(lab) as session:

        def before():
            if entries:
                disconnect.set()
                permit = session.directory / client.run_id / "camera_permit.json"
                deadline = time.monotonic() + 5
                while permit.is_file():
                    if time.monotonic() > deadline:
                        pytest.fail("The camera monitor never notified the worker")
                    time.sleep(0.01)
            entries.append(True)

        expected = (
            "movie server disconnected" if can_write_fault else "permit was revoked"
        )
        with pytest.raises(RuntimeError, match=expected):
            session.run(
                lab.compile(experiment(before)),
                progress=False,
                cameras={"science": client},
            )
    receipt = json.loads(
        (session.directory / client.run_id / "execution_receipt.json").read_text(
            encoding="utf-8"
        )
    )
    assert receipt["completed_shots"] == [{"point": 0, "shot": 0}]
    assert receipt["last_submitted_shot"] == {"point": 0, "shot": 0}
    assert receipt["camera_receipt"]["status"] == "aborted"


def test_stationary_run_renews_camera_owner_and_worker_permit(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    compiled = demo_lab().compile(experiment())
    posted_twice = threading.Event()
    states = []

    class Client:
        timeout = 1

        def arm(self, run_id):
            return {"run_id": run_id, "status": "armed", "readback": {"sdk": "fake"}}

        def status(self, run_id):
            return {"run_id": run_id, "status": "armed"}

        def progress(self, run_id, progress):
            states.append(progress)
            if len(states) > 1:
                posted_twice.set()
            return self.status(run_id)

        def abort(self, run_id, reason):
            return {"run_id": run_id, "status": "aborted"}

    run = camera_client.CameraRun(
        compiled, {"science": Client()}, tmp_path.name, tmp_path
    )
    gate = _CameraGate(tmp_path, run.arm)
    gate.after_initialize()
    try:
        initial = run.permit_path.stat().st_mtime_ns
        assert posted_twice.wait(5)
        deadline = time.monotonic() + 2
        while initial == run.permit_path.stat().st_mtime_ns:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        assert all(
            s == {"point": None, "shot": None, "completed_shots": 0, "total_shots": 2}
            for s in states
        )
        gate.check()
        # Simulate a host that died during a long kernel. No fault record exists.
        expired = time.time() - 2 * run.lease_s
        os.utime(run.permit_path, (expired, expired))
        with pytest.raises(RuntimeError, match="permit expired"):
            gate.check()
    finally:
        run.abort("test complete")
    with pytest.raises(RuntimeError, match="permit was revoked"):
        gate.check()


@pytest.mark.parametrize("transition", ["arm", "lost", "abort"])
def test_prepared_heartbeat_owns_camera_without_permitting_shots(
    tmp_path, monkeypatch, transition
):
    monkeypatch.chdir(tmp_path)
    compiled = demo_lab().compile(experiment())
    heartbeat_in_flight = threading.Event()
    release_reply = threading.Event()
    heartbeats = []
    arm_calls = []

    class Client:
        phase = "prepared"

        def prepare(self, run_id, plan):
            return {"run_id": run_id, "status": self.phase}

        def progress(self, run_id, snapshot):
            if self.phase == "prepared":
                heartbeats.append((time.monotonic(), snapshot))
                if len(heartbeats) == 2:
                    heartbeat_in_flight.set()
                    if not release_reply.wait(5):
                        raise TimeoutError("test heartbeat was never released")
                    if transition == "lost":
                        return {
                            "run_id": run_id,
                            "status": "failed",
                            "error": "lease lost",
                        }
            return {"run_id": run_id, "status": self.phase}

        def arm(self, run_id):
            arm_calls.append(run_id)
            self.phase = "armed"
            return {"run_id": run_id, "status": self.phase, "readback": {"sdk": "fake"}}

        def status(self, run_id):
            return {"run_id": run_id, "status": self.phase}

        def abort(self, run_id, reason):
            self.phase = "aborted"
            return {"run_id": run_id, "status": self.phase}

    run = camera_client.CameraRun(
        compiled, {"science": Client()}, tmp_path.name, tmp_path
    )
    errors = []

    def switch():
        try:
            if transition == "abort":
                run.abort("worker stopped during initialization")
            else:
                run.arm()
        except RuntimeError as error:
            errors.append(str(error))

    start = time.monotonic()
    run.prepare()
    try:
        assert heartbeat_in_flight.wait(5)
        assert heartbeats[0][0] >= start + 0.99
        assert all(
            s == {"point": None, "shot": None, "completed_shots": 0, "total_shots": 2}
            for _, s in heartbeats
        )
        prepared_thread = run.thread
        switcher = threading.Thread(target=switch)
        switcher.start()
        # Arm and abort both wait for the previous owner's request to complete.
        assert run.quit.wait(2)
        assert not arm_calls
        assert not run.permit_path.exists()
        release_reply.set()
        switcher.join(5)
        assert not switcher.is_alive()
        assert not prepared_thread.is_alive()
        if transition == "arm":
            assert arm_calls == [tmp_path.name]
            assert run.permit_path.is_file()
        else:
            assert not arm_calls
            assert not run.permit_path.exists()
        if transition == "lost":
            assert "lease lost" in errors[0]
        else:
            assert not errors
    finally:
        release_reply.set()
        run.abort("test complete")
