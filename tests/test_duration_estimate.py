"""Compile-time timing against actual host boundaries and exported device windows."""

import json
from collections import Counter
from dataclasses import replace

import pytest
from test_host_calls import scan
from test_native_dsl import LAB, _timed_experiment
from test_native_dsl import package as package  # noqa: F401
from test_standalone_spectrum_backend import card_lab, shot_program

from examples.host_call_demo import demo_lab
from taiyidsl import Experiment, LabConfig, Qubit, Square, ns, play
from taiyidsl import notebook as notebook_env
from taiyidsl.run_history import save_timing


@pytest.mark.parametrize("mode", ["cyclic", "sequential"])
@pytest.mark.parametrize("scope", ["global", "chunk"])
def test_estimate_uses_plan_boundaries_without_running_callbacks(
    tmp_path, monkeypatch, mode, scope
):
    monkeypatch.chdir(tmp_path)
    compiled = demo_lab().compile(
        scan(mode, pytest.fail, scope=scope, xs=(10, 10), chunked=True)
    )
    estimate = compiled.estimate_duration()
    assert estimate["total_shots"] == 12
    assert estimate["estimated_uploads"] == 0
    assert estimate["known_hardware_s"] == pytest.approx(24e-6)
    assert estimate["point_durations_s"] == pytest.approx([1e-6, 2e-6, 3e-6] * 2)
    assert estimate["estimated_total_s"] is None
    assert {c["id"]: c["count"] for c in estimate["calls"]} == Counter(
        event["id"] for event in compiled.preview_host_calls()
    )


def test_large_average_counts_do_not_enumerate_each_shot(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    c = demo_lab().compile(scan("cyclic", pytest.fail))
    shots = 10**12
    compiled = replace(
        c, shots=shots, host_execution_plan={**c.host_execution_plan, "shots": shots}
    )
    estimate = compiled.estimate_duration()
    assert [site["count"] for site in estimate["calls"]] == [
        1,
        shots,
        2 * shots,
        6 * shots,
    ]


def test_history_and_partial_manual_reference_follow_call_counts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    costs = {"call_seconds": {2: 0.5}}
    lab = demo_lab()
    c = lab.compile(scan("cyclic", print), timing=costs)
    costs["call_seconds"][2] = 999
    partial = c.estimate_duration()
    assert partial["estimated_total_s"] is None
    assert partial["calls"][2]["seconds_per_call"] == 0.5
    hardware = {
        "overhead_s": 0.2,
        "shot_overhead_s": 0.02,
        "call_seconds": dict.fromkeys(["0", "1", "2", "3"], 0),
    }
    save_timing(c, "demo", hardware)
    assert c.estimate_duration()["estimated_total_s"] is None
    cyclic = c.estimate_duration(execution_mode="demo")
    assert cyclic["estimated_total_s"] == pytest.approx(2.440024)
    sequential = lab.compile(scan("sequential", print))
    estimate = sequential.estimate_duration(
        timing={"call_seconds": {2: 0.5}}, execution_mode="demo"
    )
    assert estimate["estimated_total_s"] == pytest.approx(1.440024)
    assert estimate["timing_source"] == "history+manual"
    with pytest.raises(ValueError, match="Unknown exp.call site ID"):
        c.estimate_duration(timing={"call_seconds": {42: 0.5}})
    with pytest.raises(ValueError, match="nonnegative"):
        c.estimate_duration(timing={"overhead_s": -0.5})


def test_compile_summary_is_automatic_in_a_notebook(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    lab = demo_lab()
    exp = scan("cyclic", print)
    monkeypatch.setattr(notebook_env, "in_notebook", lambda: True)
    lab.compile(exp)
    output = capsys.readouterr().out
    assert "6 个扫描点 × 2 次 cyclic 平均 = 12 个 shot" in output
    assert "24 µs" in output and "待估算" in output
    assert "[2] print × 4" in output
    lab.compile(exp, summary=False)
    assert not capsys.readouterr().out
    monkeypatch.setattr(notebook_env, "in_notebook", lambda: False)
    c = lab.compile(exp)
    assert not capsys.readouterr().out
    assert c.estimate_duration()["estimated_total_s"] is None


@pytest.mark.parametrize("mode", ["awg", "dds"])
def test_single_card_estimate_matches_uploaded_program(tmp_path, monkeypatch, mode):
    monkeypatch.chdir(tmp_path)
    q = Qubit("q")
    pulse = Square(320 * ns, frequency=2.75e6, amplitude=0.37)
    exp = Experiment("single_card", [q])
    with exp.average(2), exp.realtime():
        play(q.rf, pulse)
    compiled = card_lab(mode).compile(exp)
    program = shot_program(compiled)
    samples = program[
        "physical_duration_samples" if mode == "awg" else "duration_samples"
    ]
    seconds = samples / compiled.setup.standalone_spectrum.card.sample_rate_hz
    if mode == "awg":
        assert seconds > compiled.points[0].duration_mu * compiled.setup.tick_seconds
    assert compiled.estimate_duration()["known_hardware_s"] == pytest.approx(
        2 * seconds
    )
    shots = 10**12
    long_run = replace(
        compiled,
        shots=shots,
        host_execution_plan={**compiled.host_execution_plan, "shots": shots},
    )
    assert long_run.estimate_duration()["estimated_uploads"] == (
        1 if mode == "awg" else shots
    )


def test_hybrid_native_tail_matches_exported_kernel_drain(
    tmp_path, monkeypatch, package
):
    monkeypatch.chdir(tmp_path)
    compiled = LabConfig.load(LAB).compile(_timed_experiment(package))
    out = tmp_path / "hybrid"
    compiled.export(out)
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    rows = manifest["native_artiq"]["points"]
    seconds = compiled.setup.spectrum.artiq_tick_seconds
    ends = [row["minimum_drain_end_mu_from_B"] * seconds for row in rows]
    estimate = compiled.estimate_duration()
    assert estimate["point_durations_s"] == pytest.approx(ends, abs=1e-13)
    assert estimate["runtime_native_prefixes"] == ["prepare_MOT"]
    assert estimate["estimated_total_s"] is None
