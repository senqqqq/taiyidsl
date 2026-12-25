"""Wall-clock estimates, display boundaries and reuse of measured host costs."""

from types import SimpleNamespace

import pytest
from test_host_calls import scan

from examples.host_call_demo import demo_lab
from examples.spectrum_standalone import single_card_lab
from taiyidsl import Experiment, Qubit, Square, ns, play
from taiyidsl.run_history import read_timing, save_timing
from taiyidsl.runtime import progress as progress_module
from taiyidsl.runtime.progress import RunProgress, _lines


@pytest.mark.parametrize("mode", ["awg", "dds"])
def test_run_clock_excludes_upload_and_callback_from_shot_rate(
    tmp_path, monkeypatch, mode
):
    monkeypatch.chdir(tmp_path)
    now = [0.0]
    monkeypatch.setattr(
        progress_module, "time", SimpleNamespace(monotonic=lambda: now[0])
    )
    q = Qubit("q0")
    exp = Experiment("host_costs", [q])
    with exp.average(2):
        exp.call(print)
        with exp.realtime():
            play(q.rf, Square(320 * ns, amplitude=0.2, frequency=1e6))
    compiled = single_card_lab(
        mode, serial_number="OFFLINE", address=None, emulation=True
    ).compile(exp)
    snapshots = []
    tracker = RunProgress(compiled, snapshots.append, execution_mode="injected_sdk")
    (site,) = compiled.host_execution_plan["calls"]

    def settle(*_):
        now[0] += 0.5

    now[0] += 1  # one-time initialization
    for shot in range(2):
        tracker.call(site, 0, shot, settle)
        if shot == 0 or mode == "dds":
            tracker.stage("uploading", 0, shot)
            now[0] += 2  # AWG reuses its upload; DDS submits again per shot
        tracker.stage("executing", 0, shot)
        now[0] += 0.02
        tracker.completed(0, shot)
    first = next(p for p in snapshots if p["stage"] == "shot_completed")
    remaining_upload = 0 if mode == "awg" else 2
    assert first["eta_s"] == pytest.approx(0.52 + remaining_upload)
    tracker.stage("finishing")
    receipt = {
        "execution_mode": "injected_sdk",
        "completed_shots": tracker.confirmed_shots(),
        "timing": tracker.timing(),
    }
    tracker.validate_receipt(receipt)
    now[0] += 0.04  # final receipt commit
    tracker.finish(receipt)
    timing = receipt["timing"]
    assert timing["elapsed_s"] == pytest.approx(4.04 + remaining_upload)
    assert timing["stage_seconds"]["uploading"] == pytest.approx(2 + remaining_upload)
    assert timing["call_seconds"] == pytest.approx({"0": 0.5})
    device_time = tracker.estimate["point_durations_s"][0]
    assert timing["shot_overhead_s"] == pytest.approx(0.02 - device_time)
    assert snapshots[-1]["elapsed_s"] == pytest.approx(4.08 + remaining_upload)
    assert compiled.estimate_duration()["estimated_total_s"] is None
    predicted = compiled.estimate_duration(execution_mode="injected_sdk")
    assert predicted["estimated_total_s"] == pytest.approx(4.08 + remaining_upload)


def test_failed_callback_cost_excludes_abort_and_observer_is_optional(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    now = [0.0]
    monkeypatch.setattr(
        progress_module, "time", SimpleNamespace(monotonic=lambda: now[0])
    )
    compiled = demo_lab().compile(scan("cyclic", print))

    def display(_snapshot):
        raise RuntimeError("notebook was closed")

    def fail(*_):
        now[0] += 2
        raise ValueError("power supply offline")

    tracker = RunProgress(compiled, display)
    site = compiled.host_execution_plan["calls"][0]
    with pytest.raises(ValueError, match="power supply offline") as caught:
        tracker.call(site, None, None, fail)
    now[0] += 10
    tracker.fail(caught.value)
    timing = tracker.timing()
    assert timing["call_total_s"] == {"0": 2}
    assert timing["stage_seconds"]["aborting"] == 10
    assert timing["completed_shots"] == 0
    assert not (tmp_path / "output/run_timing").exists()


def test_matching_history_reweights_scopes_and_rejects_corrupt_reference(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    lab = demo_lab()
    cyclic = lab.compile(scan("cyclic", print))
    sequential = lab.compile(scan("sequential", print))
    profile = {
        "overhead_s": 0.2,
        "shot_overhead_s": 0.02,
        "call_seconds": {"0": 0, "1": 0, "2": 0.5, "3": 0},
    }
    save_timing(cyclic, "hardware", profile)
    assert sequential.estimate_duration()["estimated_total_s"] == pytest.approx(
        1.440024
    )
    assert read_timing(cyclic, execution_mode="demo") is None
    (path,) = (tmp_path / "output/run_timing").glob("*.json")
    path.write_text("incomplete reference", encoding="utf-8")
    assert cyclic.estimate_duration()["estimated_total_s"] is None


def test_display_keeps_last_incomplete_percent_below_one_hundred():
    snapshot = dict(
        name="scan",
        completed_shots=999,
        total_shots=1000,
        point=None,
        status="running",
        stage="executing",
        elapsed_s=5,
        eta_s=None,
    )
    assert "99%" in _lines(snapshot)[0]
