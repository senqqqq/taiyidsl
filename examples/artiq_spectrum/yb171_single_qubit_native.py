"""Host declarations for the fixed-array 171Yb single-qubit tutorial."""

from pathlib import Path

from taiyidsl import NativeModule, ms, us

EXPOSURE = 201 * ms
REARM = 50 * ms
LIGHT_LEAD = 1 * ms
IMAGE_SETUP = 30 * ms
BLOWAWAY_TAIL = 10 * us
CAMERA_TTL = "ttl_MindVision_Cam"


def _timing(exposure_s, rearm_s):
    exposure = 0 * ms + exposure_s
    rearm = 0 * ms + rearm_s
    if float(exposure) <= float(LIGHT_LEAD) or float(rearm) <= 0:
        raise ValueError(
            "Exposure must exceed the 1 ms light lead; rearm must be positive"
        )
    return exposure, rearm


def camera_profile(
    *,
    exposure_s=EXPOSURE,
    rearm_s=REARM,
    backend="dcam",
    exposure_control="trigger_width",
):
    """Positive exposure pulse or a rising edge with matched fixed exposure."""
    exposure, rearm = _timing(exposure_s, rearm_s)
    if backend not in ("dcam", "mindvision"):
        raise ValueError("Select the connected dcam or mindvision camera")
    profile = {
        "backend": backend,
        "exposure_control": exposure_control,
        "trigger_polarity": "positive",
        "min_trigger_interval_s": float(exposure + rearm),
        "binning": 1,
    }
    if exposure_control == "fixed":
        profile["exposure_s"] = float(exposure)
    elif exposure_control == "trigger_width":
        profile["min_rearm_s"] = float(rearm)
    else:
        raise ValueError("Select fixed or trigger_width exposure control")
    return profile


def create_atoms(
    artiq_master, *, exposure_s=EXPOSURE, rearm_s=REARM, blowaway_s=3 * ms, **optics
):
    """Pin the local MOT source; optional optics override native build defaults."""
    exposure, rearm = _timing(exposure_s, rearm_s)
    blowaway = 0 * ms + blowaway_s
    if float(blowaway) <= 0:
        raise ValueError("Blowaway duration must be positive")
    lib = Path(artiq_master) / "lib"
    # The lab base binds these devices in build(), including the idle paths.
    # AtomPreparation suppresses only its unused master scheduler request.
    resources = (
        "AOM_556_Lock AOM_399_Push AOM_578_Shift AOM_399_Probe AOM_759_Switch "
        "AOM_399_3DMOT AOM_399_2DMOT AOM_556_pump AOM_399_zeeman "
        "AOM_556_Probe AOM_556_3DMOT AOM_556_Raman zotino0 led2 "
        "ttl_MindVision_Cam ttl_Camera_Trig ttl_399_Probe_Sh ttl_399_Push_Sh "
        "ttl_399_3DMOT_Sh ttl_556_3DMOT_Sh ttl_556_Probe_Sh ttl_556_3D_3_Sh"
    ).split()
    return NativeModule.from_package(
        root=Path(__file__).resolve().parent,
        entry="yb171_single_qubit_atoms:SingleQubitAtoms",
        name="atoms",
        source_overrides={
            "lib": lib / "__init__.py",
            "lib._GreenMOTbase": lib / "_GreenMOTbase.py",
        },
        resources=resources,
        build_kwargs=dict(
            exposure_s=float(exposure),
            rearm_s=float(rearm),
            image_setup_s=float(IMAGE_SETUP),
            light_lead_s=float(LIGHT_LEAD),
            blowaway_s=float(blowaway),
            blowaway_tail_s=float(BLOWAWAY_TAIL),
            **optics,
        ),
        methods={
            "load": {},
            "fluorescence": {
                "duration": IMAGE_SETUP + exposure + rearm,
                "frame": {
                    "device": CAMERA_TTL,
                    "polarity": "positive",
                    "width": exposure,
                },
            },
            "prepare": {},
            "blowaway": {"duration": blowaway + BLOWAWAY_TAIL},
        },
        initialize="initialize_atoms",
        after_shot="restore",
    )
