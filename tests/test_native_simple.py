"""Compare exported native camera kernels on a simulated nanosecond clock."""

import sys
from dataclasses import asdict
from unittest.mock import patch

import pytest
from test_native_export import TTL, Clock, Core

from examples.artiq_spectrum import native_camera_scan, native_camera_scan_simple
from taiyidsl import Experiment, LabConfig, NativeModule, Qubit, Square, play, us
from taiyidsl.backends.artiq.mock_drivers import _fake_artiq

HERE = native_camera_scan.HERE


def without_source_locations(value):
    if isinstance(value, dict):
        return {
            k: without_source_locations(v) for k, v in value.items() if k != "source"
        }
    if isinstance(value, (tuple, list)):
        return [without_source_locations(item) for item in value]
    return value


def execute_scan(compiled, directory, monkeypatch, *, camera, other_ttls=()):
    compiled.export(directory)
    path = directory / "artiq" / "experiment.py"
    clock = Clock(work_mu=0)
    devices = {name: TTL(clock, name) for name in (camera, *other_ttls)}
    devices["core"] = Core(clock)
    shots = []
    monkeypatch.syspath_prepend(str(HERE))
    with patch.dict(sys.modules), _fake_artiq(clock, devices):
        # Each export imports the same lab package against its own device clock.
        for module in list(sys.modules):
            if module in {"native", "native_stages"} or module.startswith(
                ("native.", "native_stages.", "_taiyidsl_native_support_")
            ):
                del sys.modules[module]
        artiq = sys.modules["artiq.experiment"]

        class HasEnvironment(artiq.EnvExperiment):
            def __init__(self, parent, **build_kwargs):
                self.build(**build_kwargs)

            def setattr_device(self, name):
                setattr(self, name, self.get_device(name))

        artiq.HasEnvironment = HasEnvironment
        artiq.EnvExperiment.setattr_device = HasEnvironment.setattr_device
        artiq.us = 1e-6
        artiq.delay = lambda seconds: clock.at_mu(clock.cursor + round(seconds * 1e9))
        scope = {"__name__": "native_scan_trace"}
        exec(compile(path.read_bytes(), path, "exec"), scope)
        runtime = scope["GeneratedExperiment"]()
        runtime.build()
        runtime.prepare()
        runtime._validate_target()
        runtime.initialize_devices()
        runtime.initialize_native_once()
        mot = runtime.native_context.mot if "native_prepare" in other_ttls else None
        if mot is not None:
            assert mot.initializations == 1
        assert not any(edge == f"{camera}.on" for edge, _ in clock.trace)
        assert (f"{camera}.off", clock.cursor) in clock.trace
        for point, shot in compiled.execution_order():
            clock.trace.clear()
            getattr(runtime, f"point_{point}")()
            shots.append(((point, shot), clock.trace.copy()))
            if mot is not None:
                assert mot.completed_shots == len(shots)
        runtime.finalize_native_session()
        if mot is not None:
            assert mot.initializations == 1
    return shots


def check_qcmos_frames(row, expected):
    assert [(f["label"], f["stage"]) for f in row["frames"]] == expected
    for frame in row["frames"]:
        assert (frame["device"], frame["kind"], frame["trigger_polarity"]) == (
            "ttl_Orca_Cam",
            "image",
            "positive",
        )
        assert frame["width_s"] == pytest.approx(100e-6)


def test_trigger_only_emits_one_positive_pulse_and_no_other_outputs(
    tmp_path, monkeypatch
):
    lab = LabConfig.load(HERE / "lab_simulated.json")
    compiled = lab.compile(native_camera_scan_simple.build_trigger_test())
    plan = compiled.camera_plan("science")
    assert (plan["total_shots"], plan["total_images"], plan["total_clear"]) == (1, 1, 0)
    (row,) = plan["points"]
    check_qcmos_frames(row, [("take_image", "prefix")])
    assert not compiled.points[0].physical_events  # No separate DSL TTL or RF.
    ((key, trace),) = execute_scan(
        compiled, tmp_path, monkeypatch, camera="ttl_Orca_Cam"
    )
    assert key == (0, 0)
    (on, rise), (off, fall) = [
        item for item in trace if item[0].endswith((".on", ".off"))
    ]
    assert (on, off, fall - rise) == ("ttl_Orca_Cam.on", "ttl_Orca_Cam.off", 100_000)


def test_simple_scan_preserves_gate_and_brackets_it_with_two_qcmos_pulses(
    tmp_path, monkeypatch
):
    lab = LabConfig.load(HERE / "lab_simulated.json")
    explicit = lab.compile(native_camera_scan.build_experiment())
    simple = lab.compile(native_camera_scan_simple.build_experiment())
    assert simple.host_execution_plan == explicit.host_execution_plan
    for before, after in zip(explicit.points, simple.points, strict=True):
        assert (before.origin_mu, before.duration_mu) == (
            after.origin_mu,
            after.duration_mu,
        )
        for events in ("logical_events", "physical_events"):
            # Include card steps, sample hashes, phases and durations, omitting
            # only the authoring line which moved to the new experiment file.
            assert [
                without_source_locations(asdict(e)) for e in getattr(before, events)
            ] == [without_source_locations(asdict(e)) for e in getattr(after, events)]
    plan = simple.camera_plan("science")
    assert (plan["total_shots"], plan["total_images"], plan["total_clear"]) == (
        12,
        24,
        0,
    )
    for i, row in enumerate(plan["points"]):
        assert row["coordinates"] == pytest.approx(
            {"bias_mV": [10, 20][i // 3], "duration": (i % 3 + 1) * 1e-6}
        )
        check_qcmos_frames(row, [("before_gate", "prefix"), ("after_gate", "suffix")])
    shots = execute_scan(
        simple,
        tmp_path,
        monkeypatch,
        camera="ttl_Orca_Cam",
        other_ttls=("awg_trigger_a", "awg_trigger_b"),
    )
    assert [key for key, _ in shots] == [(p, s) for s in range(2) for p in range(6)]
    for (point, _), trace in shots:
        first, last = [t for edge, t in trace if edge == "ttl_Orca_Cam.on"]
        first_end, last_end = [t for edge, t in trace if edge == "ttl_Orca_Cam.off"]
        assert first_end - first == last_end - last == 100_000
        (a,) = [t for edge, t in trace if edge == "awg_trigger_a.on"]
        (b,) = [t for edge, t in trace if edge == "awg_trigger_b.on"]
        assert first_end <= a == b < last
        assert last - a == 512 + (point % 3 + 1) * 1000
        assert trace[-1] == ("wait", last_end)


def test_explicit_four_frame_example_keeps_clear_light_and_mot_lifecycle(
    tmp_path, monkeypatch
):
    lab = LabConfig.load(HERE / "lab_simulated.json")
    explicit = lab.compile(native_camera_scan.build_experiment())
    plan = explicit.camera_plan("science")
    assert (
        plan["total_shots"],
        plan["total_frames"],
        plan["total_images"],
        plan["total_clear"],
    ) == (12, 48, 36, 12)
    for i, row in enumerate(plan["points"]):
        assert row["coordinates"] == pytest.approx(
            {"bias_mV": [10, 20][i // 3], "duration": (i % 3 + 1) * 1e-6}
        )
        assert [(f["label"], f["kind"], f["stage"]) for f in row["frames"]] == [
            ("before_mot", "clear", "prefix"),
            ("before_stateprep", "image", "prefix"),
            ("before_gate", "image", "prefix"),
            ("after_gate", "image", "suffix"),
        ]
    observed = execute_scan(
        explicit,
        tmp_path,
        monkeypatch,
        camera="native_camera",
        other_ttls=(
            "imaging_light",
            "native_prepare",
            "awg_trigger_a",
            "awg_trigger_b",
        ),
    )
    assert [key for key, _ in observed] == [(p, s) for s in range(2) for p in range(6)]
    for (point, _), trace in observed:
        rises = [t for edge, t in trace if edge == "native_camera.on"]
        falls = [t for edge, t in trace if edge == "native_camera.off"]
        assert len(rises) == 4
        assert all(f - r == 10_000 for r, f in zip(rises, falls, strict=True))
        assert [t for edge, t in trace if edge == "imaging_light.on"] == rises[1:]
        assert [t for edge, t in trace if edge == "imaging_light.off"] == falls[1:]
        (a,) = [t for edge, t in trace if edge == "awg_trigger_a.on"]
        (b,) = [t for edge, t in trace if edge == "awg_trigger_b.on"]
        assert a == b and falls[2] <= a < rises[3]
        assert rises[3] - a == 512 + (point % 3 + 1) * 1000
        assert trace[-1] == ("wait", falls[3])


def test_imported_methods_are_reusable_and_validate_placement():
    from examples.artiq_spectrum.native_stages.declarations import imaging, mot

    assert mot.to_dict()["resources"] == ["native_prepare"]
    assert set(imaging.to_dict()["resources"]) == {"imaging_light", "native_camera"}
    for camera_name in ("science", "other"):
        q = Qubit("q")
        exp = Experiment("reuse", [q])
        exp.camera(
            camera_name,
            profile={
                "exposure_control": "trigger_width",
                "trigger_polarity": "positive",
            },
        )
        with exp.average(1), exp.realtime():
            imaging.take_image(frame="first")
            with exp.triggered_sequence(group="qubit_awg"):
                play(q.rf, Square(us, amplitude=0.2, frequency=30_000))
            imaging.take_image(frame="last")
            with pytest.raises(ValueError, match="exact duration"):
                mot.prepare_MOT()
        lab = LabConfig.load(HERE / "lab_simulated.json")
        plan = lab.compile(exp).camera_plan(camera_name)
        assert plan == lab.compile(exp).camera_plan(camera_name)
        assert [
            (f["camera"], f["label"], f["stage"]) for f in plan["points"][0]["frames"]
        ] == [(camera_name, "first", "prefix"), (camera_name, "last", "suffix")]


def test_sharing_requires_consent_from_both_components():
    from examples.artiq_spectrum.native_stages.declarations import mot

    state = NativeModule.from_package(
        root=HERE,
        entry="native_stages.state_prep:StatePreparation",
        methods=["state_prep"],
    )
    q = Qubit("q")
    exp = Experiment("missing_sharing", [q])
    with exp.average(1), exp.realtime():
        mot.prepare_MOT()
        state.state_prep(us)
        with exp.triggered_sequence(group="qubit_awg"):
            play(q.rf, Square(us, amplitude=0.2, frequency=30_000))
    with pytest.raises(ValueError, match="Shared resource"):
        LabConfig.load(HERE / "lab_simulated.json").compile(exp)


def test_dynamic_wiring_requires_explicit_resource_list(tmp_path):
    path = tmp_path / "lab_mot.py"
    path.write_text(
        "from artiq.experiment import HasEnvironment, kernel\n"
        "class MOT(HasEnvironment):\n"
        "    def build(self, line):\n"
        "        self.setattr_device(line)\n"
        "    @kernel\n"
        "    def prepare_MOT(self): pass\n",
        encoding="utf-8",
    )
    config = dict(
        root=tmp_path,
        entry="lab_mot:MOT",
        name="mot",
        build_kwargs={"line": "ttl20"},
        methods=["prepare_MOT"],
    )
    with pytest.raises(ValueError, match="supply explicit resources"):
        NativeModule.from_package(**config)
    mot = NativeModule.from_package(**config, resources=["ttl20"])
    exp = Experiment("dynamic_wiring", [Qubit("q")])
    with exp.average(1), exp.realtime():
        mot.prepare_MOT()
        assert exp._stack[-1].children[-1].params["package"]["name"] == "mot"


def test_probe2_reuses_settings_but_binds_frames_per_experiment():
    from examples.tweezer_native.sources.artiq_master.tweezer_dsl.native import (
        Settings,
        create_atoms,
    )

    cfg = Settings()
    atoms = create_atoms(cfg)
    cfg.imaging["duration"] = 0.08
    assert atoms.parameters["imaging"]["duration"] == 0.05
    lab = LabConfig.load(HERE / "lab_simulated.json")
    profile = {"exposure_control": "trigger_width", "trigger_polarity": "positive"}
    for camera, clear in [("science", True), ("other", False)]:
        q = Qubit("q")
        exp = Experiment("probe2", [q], parameters=atoms.parameters)
        exp.camera(camera, profile=profile)
        with exp.average(1), exp.realtime():
            atoms.image("pre", clear_first=clear)
            with exp.triggered_sequence(group="qubit_awg"):
                play(q.rf, Square(us, amplitude=0.2, frequency=30_000))
            atoms.image("post")
        c = lab.compile(exp)
        frames = c.camera_plan(camera)["points"][0]["frames"]
        expected = [("pre", "prefix"), ("post", "tail")]
        if clear:
            expected.insert(0, ("clear", "prefix"))
        assert [(f["label"], f["stage"]) for f in frames] == expected
        assert all(f["camera"] == camera for f in frames)
        assert frames[-1]["width_s"] == 0.051006368
        assert [
            a["component_method"]
            for a in c.metadata["native_artiq"]["points"][0]["tail"]
        ] == ["image"]
    exp = Experiment("missing_camera", [])
    with exp.average(1), exp.realtime():
        with pytest.raises(ValueError, match="exp.camera"):
            atoms.image("missing")
