"""Optional two-repository acceptance with a real HTTP service and simulated devices."""

import copy
import json
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import urlopen

import pytest
from test_host_call_backends import hybrid_worker_lab

from examples.host_call_demo import demo_lab, demo_session
from taiyidsl import (
    DeviceSetup,
    Experiment,
    LabConfig,
    Qubit,
    Square,
    SweepParameter,
    delay,
    ms,
    play,
    us,
)
from taiyidsl.runtime.camera_client import ImageCapClient


@pytest.fixture
def case_root(request, tmp_path):
    destination = os.environ.get("TAIYIDSL_CAMERA_EVIDENCE")
    if not destination:
        return tmp_path
    root = Path(destination).resolve() / request.node.callspec.id
    root.mkdir(parents=True, exist_ok=False)
    return root


@pytest.fixture
def camera_service(request, case_root):
    root_setting = os.environ.get("TAIYIDSL_TEST_IMAGE_CAP")
    if not root_setting:
        pytest.skip("set TAIYIDSL_TEST_IMAGE_CAP to the image_cap checkout")
    root = Path(root_setting)
    python = root / (
        ".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python"
    )
    args = [
        str(python),
        "-u",
        str(root / "acquisition_http.py"),
        "--backend",
        request.param,
        "--simulate",
        "--allow-simulated-triggers",
        "--port",
        "0",
        "--output",
        str(case_root / "images"),
    ]
    process = subprocess.Popen(args, stdout=subprocess.PIPE, encoding="utf-8")
    try:
        line = process.stdout.readline().strip()
        assert "listening on" in line, line
        yield "http://" + line.split()[-1]
    finally:
        process.terminate()
        process.wait(timeout=10)


def lab_and_submissions(backend, tmp_path, monkeypatch):
    if backend == "artiq":
        lab = demo_lab()
        return (
            lab,
            lambda: demo_session(lab),
            lambda session: (session.directory / "worker.log", "kernel_"),
        )
    original, events = hybrid_worker_lab(tmp_path, monkeypatch)
    descriptor = copy.deepcopy(original.setup._descriptor)
    descriptor["channels"]["image_ttl"] = {"instrument": "core", "device": "ttl21"}
    descriptor["signals"]["q0"]["readout"] = "image_ttl"
    db = {
        **original.setup._device_db,
        "ttl21": {"class": "TTLOut", "arguments": {"channel": 21}},
    }
    setup = DeviceSetup.from_descriptor(
        descriptor, device_db=db, spec_db=original.setup._spec_db
    )
    lab = LabConfig(setup, emulation=False, artiq_python=original.artiq_python)
    return lab, lab.connect, lambda _: (events, "point_")


def compiled_scan(lab, backend, set_bias):
    q = Qubit("q0", signals={"readout": "q0.readout", "clock": "q0.clock"})
    exp = Experiment("bias_imaging", [q], parameters={"probe_detuning_MHz": -12})
    width = SweepParameter("duration", [1, 2, 3], unit="ms")
    profile = dict(
        exposure_control="fixed",
        trigger_polarity="positive",
        exposure_s=0.0001,
        roi=[0, 0, 32, 32],
        binning=4,
    )
    camera = exp.camera("science", profile=profile, signal=q.readout, width=2 * us)
    bias = SweepParameter("bias_mV", [10, 20])
    with exp.average(2), exp.sweep(bias):
        exp.call(set_bias, bias)
        with exp.sweep(width), exp.realtime():
            camera.imageclear("before_mot")
            delay(q.readout, 50 * ms)
            camera.imagetrig("before_stateprep")
            delay(q.readout, 50 * ms)
            camera.imagetrig("before_gate")
            if backend == "artiq_spectrum":
                with exp.triggered_sequence(group="g"):
                    play(q.clock, Square(width, amplitude=0.2, frequency=1e6))
            delay(q.readout, 50 * ms)
            camera.imagetrig("after_gate")
            delay(q.readout, 50 * ms)
    return lab.compile(exp)


@pytest.mark.parametrize(
    ("backend", "camera_service"),
    [("artiq", "dcam"), ("artiq_spectrum", "mindvision")],
    indirect=["camera_service"],
)
def test_bias_scan_over_http(backend, camera_service, case_root, monkeypatch):
    monkeypatch.chdir(case_root)
    lab, connect, submission_log = lab_and_submissions(backend, case_root, monkeypatch)
    bias_commands = []
    cell_progress = []

    def set_bias(millivolts):
        bias_commands.append(millivolts)

    compiled = compiled_scan(lab, backend, set_bias)
    camera_line = "ttl" if backend == "artiq" else "ttl21"
    edge_counts = [
        sum(e.kind == "ttl_on" and e.signal == camera_line for e in p.physical_events)
        for p in compiled.points
    ]
    assert edge_counts == [4] * 6
    client = ImageCapClient(camera_service)
    stopped = threading.Event()
    at_first_delivery = {}
    with connect() as session, ThreadPoolExecutor(1) as executor:
        path, prefix = submission_log(session)

        def wire():
            # The independent SDK/core submission log drives this simulated cable.
            # Withhold all camera transfers until the second kernel was submitted.
            deadline = time.monotonic() + 30
            seen = 0
            while time.monotonic() < deadline and not stopped.is_set():
                rows = (
                    path.read_text(encoding="utf-8").splitlines()
                    if path.exists()
                    else []
                )
                submitted = sum(line.startswith(prefix) for line in rows)
                if submitted >= 2 and submitted > seen:
                    with urlopen(camera_service + "/v1/current", timeout=2) as reply:
                        run = json.load(reply)["run_id"]
                    if seen == 0:
                        received = client.status(run)["received_frames"]
                        assert received == 0
                        at_first_delivery.update(submitted=submitted, received=received)
                    order = list(compiled.execution_order())
                    count = sum(edge_counts[p] for p, _ in order[seen:submitted])
                    # Emit independent physical edges at the scan's 50 ms cadence.
                    # Sending an entire run in one burst would exercise writer
                    # overflow instead of the normal delayed-transfer scenario.
                    for _ in range(count):
                        client._request(run, "simulate", {"count": 1})
                        time.sleep(0.05)
                    seen = submitted
                    if seen == 12:
                        return
                time.sleep(0.005)
            raise AssertionError(f"Only observed {seen} shots")

        feeder = executor.submit(wire)
        try:
            result = session.run(
                compiled, cameras={"science": client}, progress=cell_progress.append
            )
            feeder.result(timeout=3)
        finally:
            stopped.set()
        (saved_path,) = session.directory.glob("run_*/execution_receipt.json")
        assert json.loads(saved_path.read_text(encoding="utf-8")) == result
    capture = result["camera_receipt"]
    assert capture["status"] == "complete" and result["hardware_status"] == "completed"
    assert bias_commands == [10, 20, 10, 20]
    assert cell_progress[-1]["percent"] == 100
    assert (
        cell_progress[-1]["completed_shots"]
        == capture["progress"]["completed_shots"]
        == 12
    )
    assert (
        len(result["completed_shots"]),
        capture["received_frames"],
        capture["saved_images"],
        capture["clear_frames"],
    ) == (12, 48, 36, 12)
    assert capture["uncertain_from"] is None
    manifest_path = Path(capture["manifest"])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    ledger = Path(manifest["frame_index"]).read_text(encoding="utf-8").splitlines()
    labels = ["before_mot", "before_stateprep", "before_gate", "after_gate"]
    raw_directory = Path(manifest["raw_directory"])
    disk_images = set(raw_directory.glob("*.tif"))
    seen_images = set()
    assert len(ledger) == 48
    for index, line in enumerate(ledger):
        row = json.loads(line)
        iteration, slot = divmod(index, 4)
        shot, point = divmod(iteration, 6)
        identity = row["planned"]
        assert result["completed_shots"][iteration] == {"shot": shot, "point": point}
        assert (identity["shot"], identity["point"], identity["slot"]) == (
            shot,
            point,
            slot,
        )
        assert identity["coordinates"] == {
            "bias_mV": [10, 20][point // 3],
            "duration": [0.001, 0.002, 0.003][point % 3],
        }
        assert identity["label"] == labels[slot]
        assert identity["kind"] == ("image" if slot else "clear")
        assert row["observed"]["received_index"] == row["sequence"] == index + 1
        candidate = raw_directory / row["raw_candidate"]
        assert candidate.is_file() == bool(slot)
        if slot:
            seen_images.add(candidate)
    assert seen_images == disk_images and len(seen_images) == 36
    with urlopen(
        f"{camera_service}/v1/runs/{capture['run_id']}/preview", timeout=2
    ) as reply:
        displayed = json.load(reply)["metadata"]
    assert displayed["parameters"] == {"probe_detuning_MHz": -12}
    assert displayed["coordinates"] == {"bias_mV": 20, "duration": 0.003}
    assert displayed["label"] == "after_gate"
    if os.environ.get("TAIYIDSL_CAMERA_EVIDENCE"):
        (case_root / "verification.json").write_text(
            json.dumps(
                {
                    "at_first_simulated_delivery": at_first_delivery,
                    "bias_commands_mV": bias_commands,
                    "last_cell_progress": cell_progress[-1],
                    "worker_receipt": str(saved_path),
                    "camera_manifest": str(manifest_path),
                    "verified_frame_slots": len(ledger),
                    "verified_tiffs": len(seen_images),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )


@pytest.mark.parametrize("camera_service", ["dcam"], indirect=True, ids=["missing-ttl"])
def test_missing_ttl_after_completed_kernel(camera_service, case_root, monkeypatch):
    monkeypatch.chdir(case_root)
    lab = demo_lab()
    q = Qubit("q0", signals={"readout": "q0.readout"})
    exp = Experiment("one_missing_trigger", [q])
    camera = exp.camera(
        "science",
        signal=q.readout,
        width=2 * us,
        profile={
            "exposure_control": "fixed",
            "trigger_polarity": "positive",
            "exposure_s": 0.0001,
            "roi": [0, 0, 32, 32],
            "binning": 4,
        },
    )
    with exp.average(1), exp.realtime():
        camera.imagetrig("atoms")
    with demo_session(lab) as session:
        with pytest.raises(RuntimeError, match="(?i)camera|capture|frame"):
            session.run(
                lab.compile(exp),
                cameras={"science": ImageCapClient(camera_service)},
                progress=False,
            )
        (receipt_path,) = session.directory.glob("run_*/execution_receipt.json")
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["hardware_status"] == "completed"
    assert (
        receipt["completed_shots"]
        == [receipt["last_submitted_shot"]]
        == [{"point": 0, "shot": 0}]
    )
    capture = receipt["camera_receipt"]
    assert capture["status"] == "failed" and capture["uncertain_from"] == 1
    assert capture["received_frames"] == capture["saved_images"] == 0
    assert Path(capture["manifest"]).is_file()


@pytest.mark.parametrize("camera_service", ["dcam"], indirect=True, ids=["warm-camera"])
def test_independent_runs_share_camera_session(camera_service, case_root, monkeypatch):
    """Real loopback HTTP, fake TTL submissions and simulated pixels only."""
    monkeypatch.chdir(case_root)
    lab = demo_lab()
    profile = dict(
        exposure_control="fixed",
        exposure_s=0.0001,
        trigger_polarity="positive",
        roi=[0, 0, 32, 32],
        binning=4,
        readout_speed=2,
    )
    client = ImageCapClient(camera_service)

    def current():
        with urlopen(camera_service + "/v1/current", timeout=2) as stream:
            return json.load(stream)

    monkeypatch.setenv("QUEST_DSL_URL", camera_service)
    manifests = set()
    with demo_session(lab) as session, ThreadPoolExecutor(1) as pool:
        cam = session.connect_camera("science", profile=profile)
        assert current()["camera_session"]["status"] == "idle"
        assert current()["run_id"] is None
        with pytest.raises(RuntimeError, match="Disconnect"):
            session.connect_camera("science", client=client, profile=profile)
        previous = None
        for i, name in enumerate(("Rabi", "Ramsey", "Echo")):
            q = Qubit("q0")
            exp = Experiment(name, [q])
            p = dict(profile, binning=2 if i == 2 else 4)
            camera = exp.camera("science", signal=q.readout, width=2 * us, profile=p)
            with exp.average(1), exp.realtime():
                camera.imagetrig(name)
            compiled = lab.compile(exp)
            log = session.directory / "worker.log"

            def feed_after_submission(n, old):
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    rid = current()["run_id"]
                    if (
                        rid
                        and old != rid
                        and sum(
                            row.startswith("kernel_")
                            for row in log.read_text().splitlines()
                        )
                        >= n
                    ):
                        cam._request(rid, "simulate", {"count": 1})
                        return
                    time.sleep(0.01)
                raise AssertionError("No corresponding fake kernel submission")

            wire = pool.submit(feed_after_submission, i + 1, previous)
            receipt = session.run(
                compiled, cameras={"science": cam} if i == 1 else None, progress=False
            )
            wire.result()
            archive = receipt["camera_receipt"]
            assert receipt["hardware_executed"] is False
            assert archive["experiment"] == name and archive["saved_images"] == 1
            assert archive["readback"]["configuration_source"] == (
                "session_configured" if i == 2 else "session_reused"
            )
            assert (
                archive["camera_lifecycle"] == "session"
                and archive["readback"]["simulated"]
            )
            manifests.add(archive["manifest"])
            row = json.loads(Path(archive["frame_index"]).read_text())
            assert (row["sequence"], row["planned"]["label"]) == (1, name)
            previous = receipt["run_id"]
            assert current()["camera_session"]["status"] == "idle"
        with demo_session(lab) as other, pytest.raises(ValueError, match="not bound"):
            other.run(compiled, cameras={"science": cam}, progress=False)
        cam.disconnect()
        cam.disconnect()  # Idempotent; a stale handle must not reopen a device.
        assert current()["camera_session"] is None
        with pytest.raises(ValueError, match="not bound"):
            session.run(compiled, cameras={"science": cam}, progress=False)
        session.connect_camera("science", client=client, profile=profile)
    assert current()["camera_session"] is None and len(manifests) == 3
