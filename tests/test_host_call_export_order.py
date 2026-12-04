"""Exercise the emitted host entry points and their offline order verifier."""

import runpy
import sys

import pytest
from test_native_dsl import LAB
from test_spectrum_backend import lab as spectrum_lab
from test_spectrum_contracts import _exported_bridge

from examples.host_call_demo import demo_lab
from taiyidsl import (
    Experiment,
    LabConfig,
    NativeKernelPackage,
    Qubit,
    Square,
    play,
    trig,
    us,
)
from taiyidsl.backends.artiq._contracts import ExportError
from taiyidsl.backends.artiq.codegen import generate_source
from taiyidsl.backends.artiq.mock_drivers import _DriverClock, _fake_artiq
from taiyidsl.backends.artiq.verification import verify_export


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (
            "self._validate_target()\n        self._taiyi_host_call()",
            "self._taiyi_host_call()\n        self._validate_target()",
        ),
        (
            "self.result_adapter.finish()",
            "self._taiyi_host_call(point, shot)\n        self.result_adapter.finish()",
        ),
    ],
)
def test_verifier_rejects_misplaced_calls(before, after):
    q = Qubit("q0")
    exp = Experiment("misplaced", [q])
    exp.call(print, "run")
    with exp.average(2):
        exp.call(print, "shot")
        with exp.realtime():
            trig(q.readout, width=us)
    compiled = demo_lab().compile(exp)
    source = generate_source(compiled)
    assert before in source
    with pytest.raises(ExportError, match="exp.call"):
        verify_export(compiled, source=source.replace(before, after))


def test_export_requires_spectrum_runner_before_root_callback(tmp_path, monkeypatch):
    q = Qubit("q")
    p = Square(4 * us, amplitude=0.2, frequency=30_000)
    exp = Experiment("unconfigured_hybrid", [q])
    exp.call(print)
    with exp.average(1), exp.realtime(), exp.triggered_sequence(group="g"):
        play(q.rf, p)
    instance = _exported_bridge(spectrum_lab().compile(exp), tmp_path)
    instance._taiyi_host_call = lambda: pytest.fail("ran before Spectrum preflight")
    instance.initialize_devices = lambda: pytest.fail("initialized unconfigured run")
    instance.result_adapter = object()
    monkeypatch.setattr(type(instance).__base__, "_validate_target", lambda self: None)
    with pytest.raises(RuntimeError, match="Configure SpectrumRunner"):
        instance.run()


def test_standalone_native_method_cannot_replace_missing_binding(tmp_path, monkeypatch):
    fixture = tmp_path / "lab_stages.py"
    fixture.write_text(
        "from artiq.experiment import kernel\n\n"
        "class Stages:\n"
        "    def build(self):\n"
        "        pass\n\n"
        "    @kernel\n"
        "    def host_call(self):\n"
        "        self.core.break_realtime()\n",
        encoding="utf-8",
    )
    stages = NativeKernelPackage.from_package(
        root=tmp_path, entry="lab_stages:Stages", resources=("core",)
    )
    q = Qubit("q")
    p = Square(4 * us, amplitude=0.2, frequency=30_000)
    exp = Experiment("native_binding", [q])
    exp.call(print)
    with exp.average(1), exp.realtime():
        stages.kernel("host_call", timing="prefix")()
        with exp.triggered_sequence(group="qubit_awg"):
            play(q.rf, p)
    output = LabConfig.load(LAB).compile(exp).export(tmp_path / "export")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "lab_stages", raising=False)
    # Let the generated loader import the pinned fixture in a mock ARTIQ SDK.
    try:
        with _fake_artiq(_DriverClock(), {}):
            generated = runpy.run_path(str(output["source"]))["GeneratedExperiment"]()
            assert callable(generated.host_call)
            with pytest.raises(
                RuntimeError, match="Missing exp.call binding for print"
            ):
                generated.run()
    finally:
        sys.modules.pop("lab_stages", None)
