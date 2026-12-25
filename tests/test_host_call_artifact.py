"""Compiled host-call descriptions, standalone exports and device timing."""

import json
import runpy

import pytest

from examples.host_call_demo import demo_lab
from taiyidsl import CompileError, Experiment, Qubit, SweepParameter, acquire
from taiyidsl.backends.artiq import verification
from taiyidsl.backends.artiq.mock_drivers import _DriverClock, _fake_artiq
from taiyidsl.compiler.store import restore_compiled
from taiyidsl.host_calls import bound_calls


def camera_scan(*, calls, record=print):
    q = Qubit("q0")
    bias = SweepParameter("bias", [10, 20], "")
    width = SweepParameter("width", [2, 5], "us")
    exp = Experiment("camera_scan", [q])
    with exp.average(2), exp.sweep(bias):
        if calls:
            exp.call(record, bias)
        with exp.sweep(width):
            if calls:
                exp.call(record, width)
            with exp.realtime():
                acquire(q.readout, duration=width, handle="image", qubits=[q])
    return exp


def test_host_calls_preserve_acquisitions_and_exported_driver_timing(
    tmp_path, monkeypatch
):
    lab = demo_lab()
    before, after = (lab.compile(camera_scan(calls=calls)) for calls in (False, True))
    assert before.points == after.points
    assert list(before.execution_order()) == list(after.execution_order())
    for point in before.points:
        assert before.acquisition_plan(point.index) == after.acquisition_plan(
            point.index
        )
    traces = []
    check_channels = verification.validate_channel_order

    def record_rtio(events, **options):
        traces.append(tuple(events))
        return check_channels(events, **options)

    monkeypatch.setattr(verification, "validate_channel_order", record_rtio)
    original = before.export(tmp_path / "original")["verification"]
    baseline = traces.copy()
    assert len(baseline) == 4 and all(len(edges) == 2 for edges in baseline)
    traces.clear()
    updated = after.export(tmp_path / "updated")["verification"]
    assert traces == baseline
    assert original["points"] == updated["points"]
    assert original["host_order"]["shots_checked"] == 8
    assert updated["host_order"]["shots_checked"] == 8
    assert updated["host_order"]["host_calls_checked"] == 12


def test_exported_plan_is_inspectable_without_bindings_and_fails_before_init(tmp_path):
    class Instrument:
        def __deepcopy__(self, memo):
            pytest.fail("copied the instrument handle")

        def set_voltage(self, value):
            pytest.fail("called the instrument during offline inspection")

    lab = demo_lab()
    compiled = lab.compile(camera_scan(calls=True, record=Instrument().set_voltage))
    paths = compiled.export(tmp_path)
    saved = json.loads(paths["compiled"].read_text(encoding="utf-8"))
    restored = restore_compiled(saved, lab.to_dict())
    assert list(restored.preview_host_calls()) == list(compiled.preview_host_calls())
    first, second = restored.host_execution_plan["calls"]
    assert (first["depth"], second["depth"]) == (1, 2)
    assert (first["args"], second["args"]) == ([{"axis": "bias"}], [{"axis": "width"}])
    preview = next(restored.preview_host_calls())
    assert (preview["source"], preview["depth"]) == (first["source"], first["depth"])
    assert first["name"].endswith("Instrument.set_voltage")
    missing = f"Missing exp.call binding for {first['name']} at {first['source']}"
    with pytest.raises(ValueError) as error:
        bound_calls(restored)
    assert missing in str(error.value)

    with _fake_artiq(_DriverClock(), {}):
        generated = runpy.run_path(str(paths["source"]))["GeneratedExperiment"]()
        generated.result_adapter = object()
        generated._validate_target = lambda: None
        generated.initialize_devices = lambda: pytest.fail("initialized unbound run")
        with pytest.raises(RuntimeError) as error:
            generated.run()
    assert missing in str(error.value)

    first["args"][0]["axis"] = "width"
    with pytest.raises(CompileError, match="modified after compilation"):
        list(restored.preview_host_calls())


def test_outer_call_cannot_bind_an_inner_axis_in_nested_arguments():
    q = Qubit("q0")
    bias = SweepParameter("bias", [10], "")
    width = SweepParameter("width", [5], "us")
    exp = Experiment("bad_argument", [q])
    with exp.average(1), exp.sweep(bias):
        exp.call(print, bias, settings={"widths": [width]})
        with exp.sweep(width), exp.realtime():
            acquire(q.readout, duration=width, handle="image", qubits=[q])
    with pytest.raises(CompileError, match="Unbound exp.call parameter width") as error:
        demo_lab().compile(exp)
    assert __file__ in str(error.value)
