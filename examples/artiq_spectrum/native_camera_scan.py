"""Compile a shot with four native camera pulses, offline on synthetic channels."""

from pathlib import Path

from taiyidsl import (
    Experiment,
    LabConfig,
    NativeModule,
    NativeProgram,
    NativeStage,
    Qubit,
    Square,
    SweepParameter,
    ms,
    play,
    us,
)

HERE = Path(__file__).resolve().parent


def build_experiment():
    q = Qubit("q")
    exp = Experiment("native_camera_bias_scan", [q])
    camera = exp.camera(
        "science",
        profile={
            "exposure_control": "trigger_width",
            "trigger_polarity": "positive",
        },
    )
    imaging = NativeModule.from_package(
        root=HERE,
        entry="native_stages.imaging:Imaging",
        resources=("native_camera", "imaging_light"),
        initialize="initialize",
    )
    mot = NativeModule.from_package(
        root=HERE,
        entry="native_stages.mot:MOT",
        resources=("native_prepare",),
        initialize="initialize",
        after_shot="after_shot",
    )
    state = NativeModule.from_package(
        root=HERE,
        entry="native_stages.state_prep:StatePreparation",
        resources=("native_prepare",),
    )

    def imaging_stage(label, *, kind="image", timing="prefix"):
        slot = camera.native_frame(
            label, device="native_camera", polarity="positive", width=10 * us, kind=kind
        )
        return NativeStage(
            "imaging",
            "clear" if kind == "clear" else "take_image",
            timing=timing,
            duration=10 * us if timing == "suffix" else None,
            camera_frames=(slot,),
        )

    native = NativeProgram(
        modules={"imaging": imaging, "mot": mot, "state": state},
        stages={
            "before_mot": imaging_stage("before_mot", kind="clear"),
            "prepare_mot": NativeStage("mot", "prepare_MOT", timing="prefix"),
            "before_stateprep": imaging_stage("before_stateprep"),
            "state_prep": NativeStage("state", "state_prep", timing="prefix"),
            "before_gate": imaging_stage("before_gate"),
            "after_gate": imaging_stage("after_gate", timing="suffix"),
        },
        shared_resources={"native_prepare": ("mot", "state")},
    )
    # Store readings in mV; this offline example does not drive a supply.
    bias = SweepParameter("bias_mV", [10, 20], unit="dimensionless")
    width = SweepParameter("duration", [1, 2, 3], unit="us")
    with exp.average(2), exp.sweep(bias), exp.sweep(width), exp.realtime():
        native.before_mot()
        native.prepare_mot()
        native.before_stateprep()
        native.state_prep(50 * ms)
        native.before_gate()
        with exp.triggered_sequence(group="qubit_awg"):
            play(q.rf, Square(width, amplitude=0.2, frequency=30_000))
        native.after_gate()
    return exp


if __name__ == "__main__":
    compiled = LabConfig.load(HERE / "lab_simulated.json").compile(build_experiment())
    plan = compiled.camera_plan("science")
    print(plan["total_shots"], "shots;", plan["total_frames"], "camera triggers")
    print([slot["label"] for slot in plan["points"][0]["frames"]])
    print(compiled.export(Path("output/native_camera_scan"))["source"])
