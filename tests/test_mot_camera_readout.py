"""Exercise the tutorial's upstream MOT readout when its lab checkout is installed."""

import importlib
import json
import os
import sys
from functools import partial
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from taiyidsl import Experiment, NativeModule, us

ROOT = Path(__file__).resolve().parents[1]
MASTER = Path(
    os.environ.get("TAIYI_ATOM_MASTER", ROOT / "output/native_lab_sources/artiq-master")
)
TUTORIAL = ROOT / "docs/tutorials/native_mot_clock_zh.ipynb"
STAGES = ROOT / "examples/artiq_spectrum"


def compile_tutorial():
    # Execute only the notebook's device descriptor, declarations and DSL body.
    cells = {
        c["id"]: "".join(c["source"])
        for c in json.loads(TUTORIAL.read_bytes())["cells"]
    }
    scope = {}
    for name in ("source-and-device-inputs", "setup"):
        exec(compile(cells[name], str(TUTORIAL), "exec"), scope)
    exp = Experiment("mot_compression_then_clock_probe", [scope["q"]])
    cam = exp.camera(
        "science",
        profile={
            "exposure_control": "fixed",
            "exposure_s": 0.001,
            "trigger_polarity": "negative",
        },
    )
    declarations = tuple(
        cam.native_frame(
            label, device="ttl_Camera_Trig", polarity="negative", width=160 * us
        )
        for label in ("A", "B", "D")
    )
    # Keep the tutorial's build options, stage order and original scan.
    scope["NativeModule"] = SimpleNamespace(
        from_package=partial(NativeModule.from_package, after_shot_frames=declarations)
    )

    def use_bound_experiment(name, qubits):
        assert name == exp.name and qubits == [scope["q"]]
        return exp

    scope["Experiment"] = use_bound_experiment
    for name in ("native-module", "native-program", "one-experiment"):
        exec(compile(cells[name], str(TUTORIAL), "exec"), scope)
    return scope["lab"].compile(exp)


def observe_readout():
    """Run the unmodified Python bodies on a 1 ns clock and record TTL changes."""
    cursor = 0
    edges, probe = [], []

    def delay(s):
        nonlocal cursor
        cursor += round(s * 1e9)

    def record(trace):
        return SimpleNamespace(
            on=lambda: trace.append(("on", cursor)),
            off=lambda: trace.append(("off", cursor)),
        )

    artiq = ModuleType("artiq.experiment")
    artiq.kernel = lambda method: method
    artiq.EnvExperiment = object
    artiq.ms, artiq.us, artiq.dB, artiq.MHz = 0.001, 1e-6, 1.0, 1e6
    artiq.delay, artiq.now_mu = delay, lambda: cursor
    replacements = {
        "artiq": ModuleType("artiq"),
        "artiq.experiment": artiq,
        "tifffile": SimpleNamespace(imwrite=None),
    }
    with (
        patch.dict(sys.modules, replacements),
        patch.object(sys, "path", [str(STAGES), str(MASTER), *sys.path]),
    ):
        for name in ("atom_preparation", "lib", "lib._GreenMOTbase"):
            sys.modules.pop(name, None)
        module = importlib.import_module("atom_preparation")
        atoms = module.AtomPreparation()
        atoms.tof_s = 0.002
        atoms.ComField_EW_for_556MOT = 0.3
        for name in (
            "core",
            "zotino0",
            "AOM_399_Probe",
            "ttl_399_Probe_Sh",
            "AOM_399_2DMOT",
            "AOM_556_3DMOT",
            "ttl_556_3DMOT_Sh",
            "ttl_MindVision_Cam",
            "ttl_556_Probe_Sh",
            "AOM_578_Shift",
            "AOM_399_zeeman",
            "AOM_759_Switch",
        ):
            setattr(atoms, name, Mock())
        atoms.ttl_Camera_Trig = record(edges)
        atoms.AOM_399_Probe.sw = record(probe)
        atoms.read_and_restore()
    return edges, probe


@pytest.mark.skipif(
    not (MASTER / "lib/_GreenMOTbase.py").is_file(),
    reason="Install the tutorial's atom-control checkout",
)
def test_mot_readout_matches_three_declared_frames():
    compiled = compile_tutorial()
    plan = compiled.camera_plan("science")
    edges, probe = observe_readout()
    assert edges == [
        ("off", 2_100_000),
        ("on", 2_260_000),
        ("off", 52_260_000),
        ("on", 52_420_000),
        ("off", 102_420_000),
        ("on", 102_580_000),
    ]
    assert [t for action, t in probe if action == "on"] == [2_250_000, 52_410_000]
    assert [p["coordinates"]["compression"] for p in plan["points"]] == [0.100, 0.120]
    assert (plan["total_shots"], plan["total_images"], plan["total_clear"]) == (2, 6, 0)
    for point in plan["points"]:
        frames = point["frames"]
        assert [f["label"] for f in frames] == ["A", "B", "D"]
        for frame, (_, fall), (_, rise) in zip(
            frames, edges[::2], edges[1::2], strict=True
        ):
            assert (
                frame["stage"] == "after_shot" and frame["device"] == "ttl_Camera_Trig"
            )
            assert frame["source"] == "atoms.read_and_restore"
            assert frame["trigger_polarity"] == "negative"
            assert frame["width_s"] == pytest.approx((rise - fall) * 1e-9)
