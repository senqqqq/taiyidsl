"""Declare camera trigger intent; the host binds a camera service at run time."""

from __future__ import annotations

import copy
import json
import math

from ..units import as_fraction
from ._context import _builder
from .instructions import delay, trig
from .values import _signal, validate_value


def _name(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a nonempty string")
    return value


def seconds(value):
    number = float(as_fraction(value, "time"))
    if not math.isfinite(number) or number <= 0:
        raise ValueError("Camera times must be positive and finite")
    return number


def camera_profile(profile):
    profile = copy.deepcopy(dict(profile))
    if profile.get("trigger_polarity") not in ("positive", "negative"):
        raise ValueError("Choose positive or negative camera trigger_polarity")
    mode = profile.get("exposure_control")
    if mode not in ("fixed", "trigger_width"):
        raise ValueError("Choose fixed or trigger_width camera exposure_control")
    if mode == "fixed" and profile.get("exposure_s") is None:
        raise ValueError("Fixed exposure requires exposure_s")
    if mode == "trigger_width" and profile.get("exposure_s") is not None:
        raise ValueError("trigger_width exposure is determined by the TTL pulse")
    if mode == "fixed" and profile.get("min_rearm_s") is not None:
        raise ValueError("min_rearm_s requires trigger_width exposure")
    for key in ("exposure_s", "min_trigger_interval_s", "min_rearm_s"):
        if profile.get(key) is not None:
            profile[key] = seconds(profile[key])
    json.dumps(profile, allow_nan=False)
    return profile


class ExperimentCamera:
    """Single-camera declaration for an experiment, also used by native stages."""

    def __init__(self, experiment, name, profile, signal, width):
        self._experiment = experiment
        self.name = _name(name, "Camera name")
        self.profile = camera_profile(profile)
        self.signal = None if signal is None else _signal(signal)
        if width is not None:
            validate_value(width, "time", "trigger width")
        self.width = width

    def _pulse(self, label, kind, width):
        builder = _builder()
        if getattr(builder, "_owner", builder) is not self._experiment:
            raise ValueError("Camera belongs to a different experiment")
        if self.signal is None:
            raise ValueError("Declare the camera TTL signal to emit an imaging pulse")
        slot = {"camera": self.name, "label": _name(label, "Frame label"), "kind": kind}
        trig(self.signal, width=self.width if width is None else width)
        builder._stack[-1].children[-1].params["camera_frame"] = slot

    def imagetrig(self, label, *, width=None):
        """Emit one TTL pulse for a named, archived image."""
        self._pulse(label, "image", width)

    def imageclear(self, label, *, width=None):
        """Emit one TTL pulse for a discarded frame and retain its metadata."""
        self._pulse(label, "clear", width)

    def native_frame(self, label, *, device, polarity, width, kind="image"):
        """Describe a native pulse. A width name binds a stage argument in seconds."""
        if kind not in ("image", "clear") or polarity not in ("positive", "negative"):
            raise ValueError("Invalid native camera frame kind or trigger polarity")
        if isinstance(width, str):
            if not width.isidentifier():
                raise ValueError(
                    "Native camera width must name a stage argument in seconds"
                )
            duration = {"width_argument": width}
        else:
            duration = {"width_s": seconds(width)}
        return {
            "camera": self.name,
            "label": _name(label, "Frame label"),
            "device": _name(device, "Native trigger device"),
            "kind": kind,
            "trigger_polarity": polarity,
            **duration,
        }

    def _sequence(self, slots, gap, width, before_frame):
        for index, (label, kind) in enumerate(slots):
            if index:
                delay(self.signal, gap)
            if before_frame is not None:
                before_frame(label)
            self._pulse(label, kind, width)

    def absorption(self, *, gap, width=None, discard_first=False, before_frame=None):
        """Emit atoms (A), probe (B) and dark (D), optionally with a leading discard."""
        slots = [("discard", "clear")] if discard_first else []
        slots.extend((role, "image") for role in ("A", "B", "D"))
        self._sequence(slots, gap, width, before_frame)

    def fluorescence(
        self,
        *,
        gap,
        width=None,
        double=False,
        background=True,
        separate_backgrounds=False,
        clear_before_each=False,
        clear_width=None,
        before_frame=None,
    ):
        """Emit single/double fluorescence images and specified background pulses."""
        if separate_backgrounds and not (double and background):
            raise ValueError("Separate backgrounds require two images with background")
        roles = ["A"]
        if double:
            roles.append("C")
        if background:
            roles.append("B")
        if separate_backgrounds:
            roles.append("B2")
        if clear_before_each and (
            self.profile["exposure_control"] != "trigger_width"
            or self.profile["trigger_polarity"] != "positive"
        ):
            raise ValueError(
                "Fluorescence Clear requires positive trigger_width pulses"
            )
        if clear_width is not None and not clear_before_each:
            raise ValueError("clear_width requires clear_before_each")
        for index, role in enumerate(roles):
            if index:
                delay(self.signal, gap)
            if clear_before_each:
                if before_frame is not None:
                    before_frame(f"clear_{role}")
                self.imageclear(
                    f"clear_{role}", width=width if clear_width is None else clear_width
                )
                delay(self.signal, gap)
            if before_frame is not None:
                before_frame(role)
            self.imagetrig(role, width=width)
