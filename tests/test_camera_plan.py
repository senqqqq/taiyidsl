"""Camera declarations match actual physical edges and do not expand averages."""

import json
from dataclasses import replace

import pytest
from test_native_components import component_runtime
from test_spectrum_backend import lab as hybrid_lab

from examples.host_call_demo import demo_lab
from taiyidsl import (
    Experiment,
    NativeModule,
    NativeProgram,
    NativeStage,
    Qubit,
    Square,
    SweepParameter,
    acquire,
    delay,
    ns,
    play,
    trig,
    us,
)

LEVEL = {"exposure_control": "trigger_width", "trigger_polarity": "positive"}
FIXED = {
    "exposure_control": "fixed",
    "exposure_s": 0.01,
    "trigger_polarity": "negative",
}


@pytest.mark.parametrize("backend", ["artiq", "artiq_spectrum"])
def test_named_slots_match_physical_edges_in_each_point(backend):
    q = Qubit("q0")
    exp = Experiment("bias", [q], parameters={"laser_detuning_MHz": -12})
    lab, signal = (
        (demo_lab(), q.readout) if backend == "artiq" else (hybrid_lab(), "camera")
    )
    camera = exp.camera("science", signal=signal, width=us, profile=LEVEL)
    axis = SweepParameter("bias", [10, 20], "dimensionless")
    length = SweepParameter("duration", [1, 2, 3], "us")
    with exp.average(2), exp.sweep(axis), exp.sweep(length), exp.realtime():
        camera.imageclear("before_mot")
        for label in ("before_stateprep", "before_gate", "after_gate"):
            delay(signal, 3 * us)
            camera.imagetrig(label, width=length)
    compiled = lab.compile(exp)
    plan = compiled.camera_plan("science")
    assert plan["parameters"] == compiled.parameters == {"laser_detuning_MHz": -12}
    assert (
        plan["total_shots"],
        plan["total_frames"],
        plan["total_images"],
        plan["total_clear"],
    ) == (12, 48, 36, 12)
    for layout, point in zip(plan["points"], compiled.points, strict=True):
        edges = [e for e in point.physical_events if e.kind == "ttl_on"]
        assert [f["start_mu"] for f in layout["frames"]] == [
            edge.start_mu for edge in edges
        ]
        assert [f["label"] for f in layout["frames"]] == [
            "before_mot",
            "before_stateprep",
            "before_gate",
            "after_gate",
        ]
        assert layout["coordinates"] == point.coordinates
        assert layout["frames"][-1]["width_s"] == pytest.approx(
            point.coordinates["duration"]
        )
    plan["points"].clear()
    assert len(compiled.camera_plan("science")["points"]) == 6


@pytest.mark.parametrize("mode", ["cyclic", "sequential"])
@pytest.mark.parametrize("scope", ["chunk", "global"])
def test_variable_layout_empty_points_and_compact_average(mode, scope):
    q = Qubit("q0")
    exp = Experiment("sparse", [q])
    camera = exp.camera("science", signal=q.readout, width=us, profile=LEVEL)
    axis = SweepParameter("bias", [0, 1, 1], "")
    with (
        exp.average(10**8, mode=mode, scope=scope),
        exp.sweep(axis, chunk_size=1),
        exp.realtime(),
    ):
        delay(q.readout, 10 * us)
        with exp.case(axis, 1):
            camera.imagetrig("probe")
    plan = demo_lab().compile(exp).camera_plan("science")
    assert [len(p["frames"]) for p in plan["points"]] == [0, 1, 1]
    assert plan["total_images"] == 2 * 10**8
    assert len(json.dumps(plan)) < 4000
    assert plan["timing"]["min_known_interval_s"] == pytest.approx(11e-6)
    assert plan["timing"]["min_known_inactive_s"] == pytest.approx(10e-6)


@pytest.mark.parametrize("inside", [True, False])
def test_timing_rejects_short_interval_inside_and_between_shots(inside):
    q = Qubit("q0")
    exp = Experiment("too_fast", [q])
    cam = exp.camera(
        "science",
        signal=q.readout,
        width=us,
        profile={**LEVEL, "min_trigger_interval_s": 20e-6},
    )
    with exp.average(2), exp.realtime():
        cam.imagetrig("first")
        if inside:
            delay(q.readout, us)
            cam.imagetrig("second")
            delay(q.readout, 24 * us)
    with pytest.raises(ValueError, match="interval"):
        demo_lab().compile(exp)


@pytest.mark.parametrize("across_shots", [False, True])
@pytest.mark.parametrize("polarity", ["positive", "negative"])
def test_rearm_uses_end_of_preceding_pulse(across_shots, polarity):
    q = Qubit("q0")
    lab = demo_lab()
    lab.setup.devices["ttl"] = replace(
        lab.setup.devices["ttl"], ttl_idle_level=int(polarity == "negative")
    )

    def plan(first_width, rearm):
        exp = Experiment("level_gap", [q])
        cam = exp.camera(
            "science",
            signal=q.readout,
            profile={
                "exposure_control": "trigger_width",
                "trigger_polarity": polarity,
                "min_trigger_interval_s": 10e-6,
                "min_rearm_s": rearm,
            },
        )
        with exp.average(2 if across_shots else 1), exp.realtime():
            cam.imageclear("first", width=first_width * us)
            delay(q.readout, (10 - first_width) * us)
            if not across_shots:
                cam.imagetrig("second", width=us)
        return lab.compile(exp).camera_plan("science")

    for width in (2, 8):
        timing = plan(width, 2e-6)["timing"]
        assert timing["min_known_interval_s"] == pytest.approx(10e-6)
        assert timing["min_known_inactive_s"] == pytest.approx((10 - width) * 1e-6)
    assert plan(2, 8e-6)["profile"]["min_rearm_s"] == 8e-6
    with pytest.raises(ValueError, match="min_rearm_s"):
        plan(8, 8e-6)


def test_rearm_requires_positive_trigger_width_threshold():
    q = Qubit("q0")
    with pytest.raises(ValueError, match="trigger_width"):
        Experiment("fixed", [q]).camera("science", profile={**FIXED, "min_rearm_s": us})
    with pytest.raises(ValueError, match="positive"):
        Experiment("zero", [q]).camera("science", profile={**LEVEL, "min_rearm_s": 0})


def test_rejects_unlabelled_ttl_on_camera_line_and_wrong_polarity():
    q = Qubit("q0")
    exp = Experiment("stray", [q])
    cam = exp.camera("science", signal=q.readout, width=us, profile=LEVEL)
    with exp.average(1), exp.realtime():
        cam.imagetrig("science")
        delay(q.readout, 3 * us)
        trig(q.readout, width=us)
    with pytest.raises(ValueError, match="Unlabelled"):
        demo_lab().compile(exp)
    mismatch = Experiment("polarity", [q])
    neg = mismatch.camera("science", signal=q.readout, width=us, profile=FIXED)
    with mismatch.average(1), mismatch.realtime():
        neg.imagetrig("atoms")
    with pytest.raises(ValueError, match="polarity"):
        demo_lab().compile(mismatch)


def test_opt_in_regular_acquisition_and_fluorescence_templates():
    q = Qubit("q0")
    exp = Experiment("fluorescence", [q])
    cam = exp.camera("science", signal=q.readout, width=3 * us, profile=LEVEL)
    with exp.average(1), exp.realtime():
        cam.fluorescence(
            gap=12 * us, double=True, clear_before_each=True, clear_width=us
        )
        delay(q.readout, 12 * us)
        acquire(
            q.readout,
            duration=us,
            handle="custom",
            qubits=[q],
            metadata={"camera": "science"},
        )
    plan = demo_lab().compile(exp).camera_plan("science")
    assert [f["label"] for f in plan["points"][0]["frames"]] == [
        "clear_A",
        "A",
        "clear_C",
        "C",
        "clear_B",
        "B",
        "custom",
    ]


NATIVE_SOURCE = """from artiq.experiment import HasEnvironment, kernel, delay_mu

class AtomCamera(HasEnvironment):
    def build(self):
        self.setattr_device("core")
        self.setattr_device("native_ttl")

    @kernel
    def initialize(self):
        pass

    @kernel
    def expose(self):
        self.native_ttl.off()
        delay_mu(80)
        self.native_ttl.on()
        delay_mu(200)

    @kernel
    def after_shot(self):
        self.expose()
        self.expose()
        self.expose()
"""


def native_experiment(root, *, declare=True, profile=FIXED):
    source = root / "native_component_prep.py"
    source.write_text(NATIVE_SOURCE, encoding="utf-8")
    q = Qubit("q")
    exp = Experiment("native_camera", [q])
    cam = exp.camera("science", profile=profile) if declare else None

    def frames(*labels):
        return (
            tuple(
                cam.native_frame(
                    label, device="native_ttl", polarity="negative", width=80 * ns
                )
                for label in labels
            )
            if declare
            else ()
        )

    mod = NativeModule.from_package(
        root=root,
        entry="native_component_prep:AtomCamera",
        resources=["native_ttl"],
        initialize="initialize",
        after_shot="after_shot",
        after_shot_frames=frames("A", "B", "D"),
    )
    program = NativeProgram(
        modules={"atoms": mod},
        stages={
            name: NativeStage(
                "atoms", "expose", timing="prefix", camera_frames=frames(name)
            )
            for name in ("before_mot", "before_stateprep")
        },
    )
    with exp.average(2), exp.realtime():
        program.before_mot()
        program.before_stateprep()
        with exp.triggered_sequence(group="g"):
            play(q.rf, Square(4 * us, frequency=1e6, amplitude=0.2))
    return hybrid_lab().compile(exp)


def test_same_native_kernel_at_named_sites_and_three_frame_hook(tmp_path, monkeypatch):
    traces = []
    for annotated in (False, True):
        compiled = native_experiment(tmp_path, declare=annotated)
        out = tmp_path / f"export-{annotated}"
        compiled.export(out)
        with component_runtime(
            (out / "artiq" / "experiment.py").read_text(encoding="utf-8"),
            tmp_path,
            monkeypatch,
        ) as (generated, clock, _):
            instance = generated()
            instance.build()
            instance.initialize_devices()
            instance.initialize_native_once()
            if annotated:
                assert [
                    label for label, _ in clock.trace if label.startswith("native.")
                ] == ["native.on"]
                assert clock.trace[-1] == ("wait", clock.cursor)
            # Submit both point kernels at the same physical clock epoch.
            clock.counter = clock.cursor = 10**6
            clock.trace.clear()
            instance.point_0()
            traces.append(clock.trace[:])
    assert traces[0] == traces[1]
    falls = [t for action, t in traces[1] if action == "native.off"]
    rises = [t for action, t in traces[1] if action == "native.on"]
    assert len(falls) == len(rises) == 5
    assert all(b - a == 80 for a, b in zip(falls, rises, strict=True))
    plan = compiled.camera_plan("science")
    assert [x["label"] for x in plan["points"][0]["frames"]] == [
        "before_mot",
        "before_stateprep",
        "A",
        "B",
        "D",
    ]
    assert all(x["start_s"] is None for x in plan["points"][0]["frames"])
    assert plan["timing"]["unknown_intervals"] and plan["total_frames"] == 10


def test_native_frame_inactive_intervals_stay_unknown(tmp_path):
    compiled = native_experiment(
        tmp_path, profile={**LEVEL, "trigger_polarity": "negative", "min_rearm_s": 0.01}
    )
    timing = compiled.camera_plan("science")["timing"]
    assert timing["unknown_intervals"] is True
    assert timing["min_known_inactive_s"] is None


def test_native_width_takes_resolved_seconds_from_stage_argument(tmp_path):
    source = tmp_path / "native_camera_width.py"
    source.write_text(
        NATIVE_SOURCE.replace(
            "def expose(self):", "def expose(self, width=80e-9):"
        ).replace("delay_mu(80)", "delay_mu(self.core.seconds_to_mu(width))"),
        encoding="utf-8",
    )
    q = Qubit("q")
    exp = Experiment("variable_native_width", [q])
    camera = exp.camera("science", profile=FIXED)
    mod = NativeModule.from_package(
        root=tmp_path, entry="native_camera_width:AtomCamera", resources=["native_ttl"]
    )
    stage = NativeStage(
        "atoms",
        "expose",
        timing="prefix",
        camera_frames=(
            camera.native_frame(
                "probe", device="native_ttl", polarity="negative", width="width"
            ),
        ),
    )
    program = NativeProgram(modules={"atoms": mod}, stages={"expose": stage})
    width = SweepParameter("width", [1, 2], "us")
    with exp.average(1), exp.sweep(width), exp.realtime():
        program.expose(width)
        with exp.triggered_sequence(group="g"):
            play(q.rf, Square(4 * us, frequency=1e6, amplitude=0.2))
    plan = hybrid_lab().compile(exp).camera_plan("science")
    assert [point["frames"][0]["width_s"] for point in plan["points"]] == pytest.approx(
        [1e-6, 2e-6]
    )
