"""Compile a qCMOS trigger without opening the camera or connecting to a core.

Run from this checkout: python -m examples.artiq_spectrum.native_camera_scan_simple
Add --scan to export the two-image RF gate scan instead of the single-pulse check.
The lab_simulated.json gate configuration is for offline export only.
"""

import argparse
from pathlib import Path

from taiyidsl import (
    Experiment,
    LabConfig,
    NativeModule,
    Qubit,
    Square,
    SweepParameter,
    barrier,
    play,
    section,
    us,
)
from taiyidsl.runtime.camera_client import ImageCapClient

HERE = Path(__file__).resolve().parent
# The two 50 us waits in GreenMOT's vertical trigger give 100 us of TTL high.
# This is a test pulse, not a measurement of the sensor's effective exposure.
PULSE_WIDTH = 100 * us
imaging = NativeModule.from_package(
    root=HERE,
    entry="native.imaging:Imaging",
    build_kwargs={"pulse_width_s": float(PULSE_WIDTH)},
    methods={
        "take_image": {
            "duration": PULSE_WIDTH,
            "frame": {
                "device": "ttl_Orca_Cam",
                "polarity": "positive",
                "width": PULSE_WIDTH,
            },
        }
    },
)
DEFAULT_PROFILE = {"exposure_control": "trigger_width", "trigger_polarity": "positive"}


def build_trigger_test(*, camera_profile=None):
    """One shot, one camera pulse; the DSL barrier emits no hardware output."""
    exp = Experiment("qcmos_one_trigger", [])
    exp.camera(
        "science", profile=DEFAULT_PROFILE if camera_profile is None else camera_profile
    )
    with exp.average(1), exp.realtime():
        imaging.take_image()
        # Native composition needs a DSL control body, but no second pulse.
        with section("end_of_shot"):
            barrier()
    return exp


def build_experiment(*, camera_profile=None):
    """Two camera pulses bracketing the RF gate; no MOT or preparation stages."""
    q = Qubit("q")
    exp = Experiment("native_camera_bias_scan", [q])
    exp.camera(
        "science", profile=DEFAULT_PROFILE if camera_profile is None else camera_profile
    )

    # bias_mV records a coordinate only; this example does not drive a supply.
    bias = SweepParameter("bias_mV", [10, 20], unit="dimensionless")
    width = SweepParameter("duration", [1, 2, 3], unit="us")
    gate = Square(width, amplitude=0.2, frequency=30000)

    with exp.average(2), exp.sweep(bias), exp.sweep(width), exp.realtime():
        imaging.take_image(frame="before_gate")
        with exp.triggered_sequence(group="qubit_awg"):
            play(q.rf, gate)
        imaging.take_image(frame="after_gate")
    return exp


def run_with_camera(lab, camera_url, *, camera_profile, token=None):
    """Run the gate scan only with verified lab wiring and camera recovery gaps."""
    compiled = lab.compile(build_experiment(camera_profile=camera_profile))
    client = ImageCapClient(camera_url, token=token)
    with lab.connect() as session:
        return session.run(compiled, cameras={"science": client})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--scan", action="store_true", help="export the two-image gate scan"
    )
    args = parser.parse_args()
    lab = LabConfig.load(HERE / "lab_simulated.json")
    compiled = lab.compile(build_experiment() if args.scan else build_trigger_test())
    plan = compiled.camera_plan("science")
    print(
        f"Plan: shots={plan['total_shots']}, triggers={plan['total_frames']}, "
        f"clear={plan['total_clear']}, images={plan['total_images']}"
    )
    print("Frames per shot:", [slot["label"] for slot in plan["points"][0]["frames"]])
    directory = Path("output/native_camera_scan_simple") / (
        "scan" if args.scan else "trigger"
    )
    print("ARTIQ kernel source:", compiled.export(directory)["artiq"]["source"])


if __name__ == "__main__":
    main()
