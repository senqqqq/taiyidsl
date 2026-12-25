"""Verify that a session can execute every declared camera and detector action."""

from collections.abc import Mapping

CAMERA_PERMIT = "camera_permit.json"
CAMERA_FAULT = "camera_fault.json"


def bound_camera(plans, cameras, acquisitions):
    if not isinstance(cameras, Mapping):
        raise TypeError("cameras must map a compiled camera name to its client")
    if len(plans) > 1:
        raise ValueError("A hardware session supports one camera per run")
    if plans.keys() != cameras.keys():
        raise ValueError(
            f"Camera binding differs from compiled plan: expected {list(plans)}, "
            f"received {list(cameras)}"
        )
    name = next(iter(plans), None)
    for kind, params in acquisitions:
        if "camera_frame" in params and (
            name is None or params["camera_frame"]["camera"] != name
        ):
            raise ValueError("Imaging pulse has no matching camera binding")
        if kind == "measure" or (
            kind == "acquire"
            and (name is None or params.get("metadata", {}).get("camera") != name)
        ):
            raise ValueError(
                "This session has no detector adapter for this acquisition"
            )
    return name
