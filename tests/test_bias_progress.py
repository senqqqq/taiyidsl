"""Compare the displayed bias scan against session receipts and device submissions."""

import json
from functools import partial

import pytest
from test_host_call_backends import hybrid_worker_lab
from test_standalone_spectrum_runtime import awg_sdk

from examples.host_call_demo import demo_lab, demo_session
from examples.spectrum_standalone import single_card_lab
from taiyidsl import Experiment, Qubit, Square, SweepParameter, play, trig
from taiyidsl.runtime.spectrum import standalone


def offline_lab(backend, tmp_path, monkeypatch):
    if backend == "artiq":
        lab = demo_lab()

        def submissions(session):
            return (
                (session.directory / "worker.log")
                .read_text()
                .splitlines()
                .count("kernel_0")
            )

        return lab, partial(demo_session, lab), submissions
    if backend == "artiq_spectrum":
        lab, events = hybrid_worker_lab(tmp_path, monkeypatch)

        def submissions(session):
            lines = events.read_text().splitlines()
            submitted = sum(line.startswith("point_") for line in lines)
            assert lines.count("start") == submitted
            return submitted

        return lab, lab.connect, submissions

    lab = single_card_lab("awg", serial_number="101", address=None, emulation=False)
    sdk, _ = awg_sdk()
    monkeypatch.setattr(
        standalone,
        "StandaloneSpectrumSession",
        partial(standalone.StandaloneSpectrumSession, sdk=sdk),
    )
    return (
        lab,
        lab.connect,
        lambda _: sdk.log.count(("cmd", sdk.M2CMD_CARD_FORCETRIGGER)),
    )


def bias_scan(backend, q, bias, duration, enable_output, set_bias, record_shot):
    pulse = Square(duration, amplitude=0.2, frequency=1e6)
    exp = Experiment("bias_vs_duration", [q])
    exp.call(enable_output)
    with exp.average(2, mode="cyclic"), exp.sweep(bias):
        exp.call(set_bias, bias)
        with exp.sweep(duration):
            exp.call(record_shot, bias, duration)
            with exp.realtime():
                if backend == "artiq":
                    trig(q.readout, width=duration)
                elif backend == "artiq_spectrum":
                    with exp.triggered_sequence(group="g"):
                        play(q.clock, pulse)
                else:
                    play(q.rf, pulse)
    return exp


@pytest.mark.parametrize("backend", ["artiq", "artiq_spectrum", "spectrum"])
@pytest.mark.parametrize("fail", [False, True], ids=["success", "failed-bias"])
def test_bias_run_progress_matches_receipt(backend, fail, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    lab, connect, submissions = offline_lab(backend, tmp_path, monkeypatch)
    bias = SweepParameter("bias_mV", [10, 20], unit="dimensionless")
    duration = SweepParameter("duration", [1, 2, 3], unit="us")
    commands, readings, snapshots = [], [], []

    def enable_output():
        commands.append("enable")

    def set_bias(value):
        commands.append(value)
        if fail and value == 20:
            raise RuntimeError("power supply did not settle")

    def record_shot(value, width):
        readings.append((value, width))

    q = lab.qubits[0] if lab.qubits else Qubit("q0")
    compiled = lab.compile(
        bias_scan(backend, q, bias, duration, enable_output, set_bias, record_shot)
    )
    estimate = compiled.estimate_duration()
    (tmp_path / "estimate.json").write_text(
        json.dumps(estimate, indent=2), encoding="utf-8"
    )
    assert estimate["total_shots"] == 12
    assert [site["count"] for site in estimate["calls"]] == [1, 4, 12]
    if backend == "artiq":
        assert estimate["known_hardware_s"] == pytest.approx(24e-6)

    with connect() as session:
        assert not commands and not readings
        if fail:
            with pytest.raises(RuntimeError, match="power supply did not settle"):
                session.run(compiled, progress=snapshots.append)
        else:
            returned = session.run(compiled, progress=snapshots.append)
        (path,) = session.directory.glob("run_*/execution_receipt.json")
        receipt = json.loads(path.read_text(encoding="utf-8"))
        assert submissions(session) == len(receipt["completed_shots"])
    if not fail:
        assert returned == receipt
        history = compiled.estimate_duration(execution_mode=returned["execution_mode"])
        assert history["timing_source"] == "history"
        assert history["estimated_total_s"] >= estimate["known_hardware_s"]
        assert compiled.estimate_duration()["estimated_total_s"] is None
    (tmp_path / "progress.json").write_text(
        json.dumps(snapshots, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    total_done = 3 if fail else 12
    expected = [(p, s) for s in range(2) for p in range(6)][:total_done]
    assert [
        (row["point"], row["shot"]) for row in receipt["completed_shots"]
    ] == expected
    assert commands == ["enable", 10, 20] + ([] if fail else [10, 20])
    assert readings == [
        (
            compiled.points[p].coordinates["bias_mV"],
            compiled.points[p].coordinates["duration"],
        )
        for p, _ in expected
    ]

    acknowledged = []
    for row in snapshots:
        count = row["completed_shots"]
        assert row["total_shots"] == 12
        if count > len(acknowledged):
            assert count == len(acknowledged) + 1
            acknowledged.append((row["point"], row["shot"]))
            assert row["coordinates"] == compiled.points[row["point"]].coordinates
        else:
            assert count == len(acknowledged)
    assert acknowledged == expected
    last = snapshots[-1]
    assert last["status"] == receipt["status"] == ("failed" if fail else "completed")
    assert last["percent"] == (25 if fail else 100)
    assert last["elapsed_s"] >= 0
    assert receipt["timing"]["completed_shots"] == total_done
    assert receipt["timing"]["total_shots"] == 12
    if fail:
        assert (last["point"], last["shot"]) == (3, 0)
        assert last["coordinates"] == {"bias_mV": 20.0, "duration": 1e-6}
        assert last["call_name"].endswith("set_bias")
    if backend != "artiq":
        assert {"uploading", "waiting_ready", "executing", "waiting_complete"} <= {
            row["stage"] for row in snapshots
        }
