"""Exercise call boundaries at both the mixed and standalone Spectrum runners."""

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest
from test_nix_worker import build
from test_standalone_spectrum_runtime import awg_sdk

from examples.host_call_demo import demo_lab, demo_session
from examples.spectrum_standalone import single_card_lab
from taiyidsl import Experiment, Qubit, Square, SweepParameter, ns, play, trig, us
from taiyidsl.runtime import host_call_protocol, worker_env
from taiyidsl.runtime.spectrum.standalone import StandaloneSpectrumSession
from taiyidsl.runtime.worker import Worker


@pytest.mark.parametrize("fail", [False, True])
def test_standalone_host_call_precedes_card_trigger(tmp_path, monkeypatch, fail):
    monkeypatch.chdir(tmp_path)
    lab = single_card_lab("awg", serial_number="101", address=None, emulation=False)
    sdk, card = awg_sdk()
    observed = []
    failure = ValueError("source did not settle")

    def record():
        observed.append(sdk.log.count(("cmd", sdk.M2CMD_CARD_FORCETRIGGER)))
        if fail and observed[-1] == 1:
            raise failure

    q = Qubit("q0")
    exp = Experiment("standalone_calls", [q])
    exp.call(record)
    with exp.average(2):
        exp.call(record)
        with exp.realtime():
            play(q.rf, Square(640 * ns, amplitude=0.25, frequency=10e6))
    compiled = lab.compile(exp)
    with StandaloneSpectrumSession(lab, sdk=sdk) as session:
        assert observed == []
        if fail:
            with pytest.raises(ValueError, match="did not settle") as caught:
                session.run(compiled)
            assert caught.value is failure
            (path,) = session.directory.glob("run_*/execution_receipt.json")
            receipt = json.loads(path.read_text(encoding="utf-8"))
            assert receipt["completed_shots"] == [{"point": 0, "shot": 0}]
            assert "point=0, shot=1" in receipt["error_notes"][0]
            assert sdk.log.count(("cmd", sdk.M2CMD_CARD_FORCETRIGGER)) == 1
        else:
            assert len(session.run(compiled)["completed_shots"]) == 2
    assert observed == [0, 0, 1]


def test_missing_bindings_and_interrupted_reply_over_worker_pipe(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    lab = demo_lab()
    q = Qubit("q0")
    calls = []

    def record():
        calls.append(os.getpid())

    exp = Experiment("interrupted_reply", [q])
    with exp.average(3):
        exp.call(record)
        with exp.realtime():
            trig(q.readout, width=us)
    compiled = lab.compile(exp)
    export = tmp_path / "standalone_export"
    compiled.export(export)
    site = compiled.host_execution_plan["calls"][0]
    with pytest.raises(ValueError, match="Missing exp.call binding") as caught:
        Worker({}, tmp_path).run(export)
    assert site["name"] in str(caught.value) and site["source"] in str(caught.value)

    send = host_call_protocol.send_message

    def interrupt_second_ack(stream, message):
        if message.get("command") == "call_result" and message["sequence"] == 2:
            stream.close()
        else:
            send(stream, message)

    with demo_session(lab) as session:
        with pytest.raises(ValueError, match="Missing exp.call binding"):
            session.run(replace(compiled, _call_bindings=()))
        assert calls == [] and not list(session.directory.glob("run_*"))
        monkeypatch.setattr(host_call_protocol, "send_message", interrupt_second_ack)
        with pytest.raises(RuntimeError, match="outcome is unknown"):
            session.run(compiled)
        with pytest.raises(RuntimeError, match="not connected"):
            session.run(compiled)
    assert calls == [os.getpid()] * 2
    (path,) = session.directory.glob("run_*/execution_receipt.json")
    receipt = json.loads(path.read_text(encoding="utf-8"))
    assert receipt["status"] == "failed"
    assert "point=0, shot=1" in receipt["error"] and site["source"] in receipt["error"]
    assert receipt["completed_shots"] == [{"point": 0, "shot": 0}]
    log = (session.directory / "worker.log").read_text().splitlines()
    assert log.count("kernel_0") == 1


def hybrid_worker_lab(tmp_path, monkeypatch):
    """Connect the public hybrid session to the isolated core and Spectrum doubles."""
    root = Path(__file__).resolve().parents[1]
    python = Path(
        os.environ.get(
            "TAIYIDSL_TEST_NIX_PYTHON",
            root / ".toolchains/artiq9/clang64/bin/python.exe",
        )
    )
    if not python.is_file():
        pytest.skip("requires the isolated ARTIQ worker")
    double = Path(__file__).with_name("isolated_worker_double.py")
    lab, _ = build(python, False, bench=True)
    cmd, env = worker_env.launch(str(python), spectrum=True, mode="serve")
    events = tmp_path / "events"
    env.update(TAIYIDSL_TEST_CASE="bench_host_calls", TAIYIDSL_TEST_EVENTS=str(events))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        worker_env,
        "launch",
        lambda *a, **kw: ([cmd[0], "-u", str(double), *cmd[1:]], env),
    )
    return lab, events


def test_hybrid_callback_precedes_card_arm_and_point_kernel(tmp_path, monkeypatch):
    lab, events = hybrid_worker_lab(tmp_path, monkeypatch)
    snapshots = []

    def record(label):
        snapshots.append((label, events.read_text().splitlines()))

    q = Qubit("q0", signals={"clock": "q0.clock"})
    exp = Experiment("hybrid_host_calls", [q])
    x = SweepParameter("width", [4, 8], "us")
    exp.call(record, "start")
    with exp.average(2), exp.sweep(x):
        exp.call(record, "shot")
        with exp.realtime(), exp.triggered_sequence(group="g"):
            play(q.clock, Square(4 * us, amplitude=0.2, frequency=1e6))
    compiled = lab.compile(exp)
    with lab.connect() as session:
        assert snapshots == []
        receipt = session.run(compiled)
    assert len(receipt["completed_shots"]) == 4
    assert "initialize_devices" not in snapshots[0][1]
    for index, (label, lines) in enumerate(snapshots[1:]):
        assert label == "shot" and "initialize_devices" in lines
        assert lines.count("start") == index
        assert sum(line.startswith("point_") for line in lines) == index
