"""Compile a compact, physical-edge-based frame manifest for eager sessions."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from fractions import Fraction

from ..dsl.camera import camera_profile, seconds
from ..host_plan import execution_batches
from ..ir import CompileError
from ..native.declarations import NATIVE_PHASES
from .duration import device_window_ticks
from .timebase import native_factor


def _minimum(*values):
    return min((v for v in values if v is not None), default=None)


@dataclass(frozen=True)
class _Span:
    """Boundary distances in integer ticks; None marks an opaque native trigger."""

    duration: int = 0
    count: int = 0
    head: int | None = None  # start -> first trigger
    tail: int | None = None  # selected edge of last pulse -> end
    shortest: int | None = None
    unknown: bool = False

    def then(self, other):
        boundary = self.count > 0 and other.count > 0
        gap = None
        if boundary and self.tail is not None and other.head is not None:
            gap = self.tail + other.head
        head, tail = self.head, other.tail
        if not self.count and other.head is not None:
            head = self.duration + other.head
        if not other.count and self.tail is not None:
            tail = other.duration + self.tail
        return _Span(
            self.duration + other.duration,
            self.count + other.count,
            head,
            tail,
            _minimum(self.shortest, other.shortest, gap),
            self.unknown or other.unknown or (boundary and gap is None),
        )

    def repeated(self, count):
        if count == 1:
            return self
        pair = self.then(self)
        return _Span(
            self.duration * count,
            self.count * count,
            self.head,
            self.tail,
            pair.shortest,
            pair.unknown,
        )


def _shot_span(end, frames, previous_edge):
    """Measure from each pulse's selected edge to the next pulse's leading edge."""
    if not frames:
        return _Span(duration=end)
    gaps = [
        following["start_mu"] - current[previous_edge]
        if current[previous_edge] is not None and following["start_mu"] is not None
        else None
        for current, following in zip(frames, frames[1:])
    ]
    last = frames[-1][previous_edge]
    return _Span(
        end,
        len(frames),
        frames[0]["start_mu"],
        None if last is None else end - last,
        _minimum(*gaps),
        None in gaps,
    )


def _run_span(execution, spans):
    shots = execution["shots"]
    cyclic = execution["averaging_mode"] == "cyclic"
    total = _Span()
    for batch in execution_batches(execution):
        segment = _Span()
        for point in batch:
            span = spans[point]
            segment = segment.then(span if cyclic else span.repeated(shots))
        total = total.then(segment.repeated(shots) if cyclic else segment)
    return total


def _native_frames(declarations, component, stage, source, arguments):
    frames = []
    for record in declarations:
        if (
            not isinstance(record, dict)
            or not {"camera", "device", "label", "kind", "trigger_polarity"}
            <= record.keys()
            or len({"width_argument", "width_s"} & record.keys()) != 1
        ):
            raise CompileError("Use camera.native_frame() to declare native pulses")
        if record["device"] not in component["resources"]:
            raise CompileError(
                f"Native camera device {record['device']!r} is undeclared"
            )
        if (
            record["kind"] not in ("image", "clear")
            or record["trigger_polarity"] not in ("positive", "negative")
            or not isinstance(record["label"], str)
            or not record["label"].strip()
        ):
            raise CompileError("Invalid native camera frame declaration")
        width = record.get("width_s")
        if "width_argument" in record:
            parameter = record["width_argument"]
            if parameter not in arguments:
                raise CompileError(
                    f"Unknown native camera width argument {parameter!r} on {source}"
                )
            width = arguments[parameter]
        frames.append(
            {
                **record,
                "width_s": seconds(width),
                "stage": stage,
                "source": source,
                "start_mu": None,
                "end_mu": None,
                "start_s": None,
            }
        )
    return frames


def _native_sections(native, point):
    before, after = [], []
    program = native.get("package", {})
    if program.get("kind") != "native_program":
        return before, after
    declarations = native["points"][point]
    for phase in NATIVE_PHASES:
        for call in declarations.get(phase, ()):
            name = call["stage"]
            stage = program["stages"][name]
            component = program["components"][stage["component"]]
            frames = _native_frames(
                stage.get("camera_frames", ()),
                component,
                phase,
                f"{stage['component']}.{stage['method']}",
                dict(zip(stage["arguments"], call["args"], strict=True)),
            )
            (after if phase in {"suffix", "tail"} else before).extend(frames)
    for name in program["lifecycle"]["after_shot"]:
        component = program["components"][name]
        after.extend(
            _native_frames(
                component.get("after_shot_frames", ()),
                component,
                "after_shot",
                f"{name}.{component['after_shot']}",
                {},
            )
        )
    return before, after


def _control_frames(point, camera_devices, tick):
    frames, opened = [], {}
    for event in sorted(point.physical_events, key=lambda e: e.start_mu):
        if event.signal not in camera_devices or event.kind not in (
            "ttl_on",
            "ttl_off",
        ):
            continue
        slot = event.params.get("camera_frame")
        if slot is None:
            raise CompileError(
                f"Unlabelled TTL on camera device {event.signal!r} at {event.source}"
            )
        if event.signal not in opened:
            frame = {
                **slot,
                "device": event.signal,
                "trigger_polarity": "positive"
                if event.kind == "ttl_on"
                else "negative",
                "start_mu": event.start_mu,
                "start_s": float(event.start_mu * tick),
                "stage": "control",
                "source": event.source,
            }
            frames.append(frame)
            opened[event.signal] = (event, frame)
        else:
            leading, frame = opened.pop(event.signal)
            if (
                event.kind == leading.kind
                or event.start_mu <= leading.start_mu
                or event.params["camera_frame"] != leading.params["camera_frame"]
            ):
                raise CompileError(f"Malformed camera TTL edge pair at {event.source}")
            frame["end_mu"] = event.start_mu
            frame["width_s"] = float((event.start_mu - leading.start_mu) * tick)
    if opened:
        raise CompileError("Camera trigger did not return to idle")
    return frames


def compile_camera_plans(
    cameras, target, setup, mapping, points, native, axes, plan, name, parameters
):
    if target not in {"artiq", "artiq_spectrum"}:
        raise CompileError("Camera acquisition requires ARTIQ TTL control")
    camera = next(iter(cameras.values()))
    profile = camera_profile(camera.profile)
    native_parts = [_native_sections(native, p.index) for p in points]
    devices = {
        event.signal
        for p in points
        for event in p.physical_events
        if "camera_frame" in event.params
    }
    if camera.signal:
        bindings = mapping.bindings(camera.signal)
        if len(bindings) != 1 or setup.devices[bindings[0].device].kind != "ttl":
            raise CompileError("A camera signal must map to one TTL device")
        devices.add(bindings[0].device)
    for before, after in native_parts:
        devices.update(frame["device"] for frame in before + after)
    if len(devices) > 1:
        raise CompileError("One camera must use a single physical trigger input")
    if not devices:
        raise CompileError(
            "Declare a camera signal or a native camera frame on its trigger device"
        )
    tick = Fraction(str(setup.tick_seconds))
    grid = native_factor(setup) if target == "artiq_spectrum" else 1
    layouts, spans, inactive_spans = [], [], []
    per_pass_images = 0
    for point, (before, after) in zip(points, native_parts, strict=True):
        control = _control_frames(point, devices, tick)
        frames = before + control + after
        for frame in frames:
            if frame["camera"] != camera.name:
                raise CompileError(
                    f"Frame refers to undeclared camera {frame['camera']!r}"
                )
            if frame["trigger_polarity"] != profile["trigger_polarity"]:
                raise CompileError(
                    f"Trigger polarity differs for camera frame {frame['label']!r}"
                )
        per_pass_images += sum(f["kind"] == "image" for f in frames)
        end = device_window_ticks(point, grid, native.get("points", ()))
        spans.append(_shot_span(end, frames, "start_mu"))
        if profile["exposure_control"] == "trigger_width":
            inactive_spans.append(_shot_span(end, frames, "end_mu"))
        layouts.append(
            {
                "point": point.index,
                "coordinates": dict(point.coordinates),
                "frames": frames,
            }
        )
    execution = {
        k: copy.deepcopy(plan[k])
        for k in ("shots", "averaging_mode", "averaging_scope", "point_count", "chunks")
    }
    run = _run_span(execution, spans)
    shortest = None if run.shortest is None else float(run.shortest * tick)
    required = profile.get("min_trigger_interval_s")
    if required is not None and shortest is not None and shortest < required:
        raise CompileError(
            f"Camera trigger interval {shortest:g} s is below {required:g} s; "
            "add idle time within or between shots"
        )
    shortest_inactive = None
    if inactive_spans:
        idle = _run_span(execution, inactive_spans).shortest
        if idle is not None:
            shortest_inactive = float(idle * tick)
            required_idle = profile.get("min_rearm_s")
            if required_idle is not None and shortest_inactive < required_idle:
                raise CompileError(
                    f"Camera inactive interval {shortest_inactive:g} s is below "
                    f"min_rearm_s {required_idle:g} s after the preceding pulse"
                )
    images = per_pass_images * plan["shots"]
    return {
        camera.name: {
            "schema_version": 1,
            "camera": camera.name,
            "experiment": name,
            "profile": profile,
            "parameters": copy.deepcopy(parameters),
            "axes": copy.deepcopy(axes),
            "points": layouts,
            "execution": execution,
            "total_shots": len(points) * plan["shots"],
            "total_frames": run.count,
            "total_images": images,
            "total_clear": run.count - images,
            "timing": {
                "tick_s": float(tick),
                "min_known_interval_s": shortest,
                "min_known_inactive_s": shortest_inactive,
                "unknown_intervals": run.unknown,
                "time_reference": "compiled control window after native prefixes; "
                "inter-shot host overhead excluded",
            },
        }
    }
