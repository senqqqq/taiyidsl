"""Estimate the deterministic device windows and host work of an eager run."""

from __future__ import annotations

import math
from collections.abc import Mapping
from itertools import chain
from numbers import Real

from ..backends.artiq._contracts import _point_end
from ..host_calls import HostCallSchedule
from ..host_plan import execution_batches
from .timebase import native_factor

SUPPORTED_BACKENDS = {"artiq", "artiq_spectrum", "spectrum"}


def device_window_ticks(point, grid, declarations):
    """Minimum physical shot span, including padding, card tails and timed suffixes."""
    end = (_point_end(point) + grid - 1) // grid * grid
    if declarations:
        suffix = declarations[point.index].get("suffix", ())
        suffix_ticks = sum(call["duration_mu"] for call in suffix) * grid
        end = max(end, point.origin_mu + point.duration_mu + suffix_ticks)
    return end


def _device_windows(compiled):
    tick = compiled.setup.tick_seconds
    hybrid = compiled._backend.name == "artiq_spectrum"
    grid = native_factor(compiled.setup) if hybrid else 1
    native = compiled.metadata.get("native_artiq", {})
    declarations = native.get("points", [])
    return [
        device_window_ticks(point, grid, declarations) * tick
        for point in compiled.points
    ]


def _call_counts(compiled):
    plan = compiled.host_execution_plan
    calls = plan.get("calls", ())
    total = len(compiled.points) * compiled.shots
    counts = {
        call["id"]: {"run": 1, "shot": total, "sweep": 0}[call["scope"]]
        for call in calls
    }
    if any(call["scope"] == "sweep" for call in calls):
        schedule = HostCallSchedule(plan, [p.axis_indices for p in compiled.points])
        points = chain.from_iterable(execution_batches(plan))
        # Only one pass is needed. Cyclic averaging repeats each pass, while
        # sequential averaging repeats each point without re-entering its axes.
        passes = compiled.shots if schedule.cyclic else 1
        for point in points:
            for call in schedule.due(point, 0):
                if call["scope"] == "sweep":
                    counts[call["id"]] += passes
    return counts


def _resident_uploads(plan, entries):
    """Count cold loads and bank switches, compressing repeated averaging passes."""
    passes = plan["shots"] if plan["averaging_mode"] == "cyclic" else 1
    resident = None
    uploads = 0
    for batch in execution_batches(plan):
        active = (entries[p] for p in batch if entries[p] is not None)
        first = next(active, None)
        if first is None:
            continue
        first_key, first_cards = first
        if resident != first_key:
            uploads += first_cards
        resident = first_key
        for key, cards in active:
            if resident != key:
                uploads += cards * passes
            resident = key
        if resident != first_key:
            uploads += first_cards * (passes - 1)
    return uploads


def _estimated_uploads(compiled):
    """Assume a cold card at run entry. DDS submissions always occur per shot."""
    backend = compiled._backend.name
    if backend == "artiq":
        return 0
    plan = compiled.host_execution_plan
    if backend == "spectrum":
        if compiled.setup.standalone_spectrum.card.mode == "dds":
            return len(compiled.points) * compiled.shots
        entries = [(p.physical_events[0].params["program"], 1) for p in compiled.points]
        return _resident_uploads(plan, entries)

    # load_bank uploads every AWG card in the union of the chunk's groups,
    # even when the selected point only uses DDS. Idle points retain the bank.
    entries = [None] * len(compiled.points)
    dds_submissions = 0
    for chunk in plan["chunks"]:
        awg_cards = set()
        active_points = set()
        for point in chunk["points"]:
            for event in compiled.points[point].physical_events:
                if event.kind != "spectrum_program":
                    continue
                if event.params["cards"]:
                    active_points.add(point)
                for name, item in event.params["cards"].items():
                    if item["contract"].get("mode", "awg") == "dds":
                        dds_submissions += 1
                    else:
                        awg_cards.add(name)
        bank = (chunk["index"], len(awg_cards))
        for point in active_points:
            entries[point] = bank
    return dds_submissions * compiled.shots + _resident_uploads(plan, entries)


def _seconds(value, label):
    if (
        isinstance(value, bool)
        or not isinstance(value, Real)
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError(f"{label} must be a finite, nonnegative duration in seconds")
    return float(value)


def timing_reference(profile, plan):
    """Copy user-supplied seconds and bind callback estimates to stable site IDs."""
    if profile is None:
        return {}
    if not isinstance(profile, Mapping):
        raise TypeError("timing must be a mapping of duration estimates in seconds")
    allowed = {"overhead_s", "shot_overhead_s", "call_seconds"}
    for key in profile:
        if key not in allowed:
            raise ValueError(f"Unknown timing field {key!r}")
    result = {
        key: _seconds(profile[key], key)
        for key in ("overhead_s", "shot_overhead_s")
        if key in profile
    }
    if "call_seconds" in profile:
        costs = profile["call_seconds"]
        if not isinstance(costs, Mapping):
            raise TypeError("call_seconds must map exp.call site IDs to seconds")
        ids = {str(call["id"]) for call in plan.get("calls", ())}
        result["call_seconds"] = {}
        for key, value in costs.items():
            if type(key) not in (str, int) or str(key) not in ids:
                raise ValueError(f"Unknown exp.call site ID {key!r}")
            result["call_seconds"][str(key)] = _seconds(value, f"call_seconds[{key!r}]")
    return result


def estimate_duration(compiled, timing, execution_mode):
    from ..run_history import read_timing

    if compiled._backend.name not in SUPPORTED_BACKENDS:
        raise ValueError(f"No timing model for backend {compiled._backend.name!r}")
    manual = timing_reference(timing, compiled.host_execution_plan)
    history = read_timing(compiled, execution_mode=execution_mode) or {}
    supplied = compiled._duration_reference
    profile = {**history, **supplied, **manual}
    costs = {
        **history.get("call_seconds", {}),
        **supplied.get("call_seconds", {}),
        **manual.get("call_seconds", {}),
    }
    profile["call_seconds"] = costs
    windows = _device_windows(compiled)
    hardware_s = math.fsum(windows) * compiled.shots
    total = len(windows) * compiled.shots
    counts = _call_counts(compiled)
    calls = [
        {
            "id": call["id"],
            "name": call["name"],
            "count": counts[call["id"]],
            "seconds_per_call": costs.get(str(call["id"])),
        }
        for call in compiled.host_execution_plan.get("calls", ())
    ]
    estimated = None
    if (
        profile.get("overhead_s") is not None
        and profile.get("shot_overhead_s") is not None
        and all(call["seconds_per_call"] is not None for call in calls)
    ):
        estimated = (
            hardware_s
            + profile["overhead_s"]
            + total * profile["shot_overhead_s"]
            + math.fsum(call["count"] * call["seconds_per_call"] for call in calls)
        )
    sources = []
    if history:
        sources.append("history")
    if manual or supplied:
        sources.append("manual")
    native = compiled.metadata.get("native_artiq", {})

    def runtime_methods(phase):
        return list(
            dict.fromkeys(
                call.get("component_method", call["method"])
                for point in native.get("points", ())
                for call in point.get(phase, ())
            )
        )

    return {
        "total_shots": total,
        "estimated_uploads": _estimated_uploads(compiled),
        "known_hardware_s": hardware_s,
        "estimated_total_s": estimated,
        "point_durations_s": windows,
        "calls": calls,
        "timing": profile,
        "timing_source": "+".join(sources) or None,
        "runtime_native_prefixes": runtime_methods("prefix"),
        "runtime_native_tails": runtime_methods("tail"),
    }


def format_duration(seconds):
    if seconds < 1e-6 and seconds > 0:
        return f"{seconds * 1e9:.4g} ns"
    if seconds < 1e-3 and seconds > 0:
        return f"{seconds * 1e6:.4g} µs"
    if seconds < 1 and seconds > 0:
        return f"{seconds * 1000:.4g} ms"
    if seconds >= 60:
        minutes, remainder = divmod(round(seconds), 60)
        hours, minutes = divmod(minutes, 60)
        prefix = f"{hours} h " if hours else ""
        return f"{prefix}{minutes} min {remainder} s"
    return f"{seconds:.4g} s"


def compilation_summary(compiled):
    estimate = compiled.estimate_duration()
    wall = estimate["estimated_total_s"]
    source = {
        "history": "同配置历史运行",
        "manual": "手动参考",
        "history+manual": "同配置历史运行和手动参考",
    }.get(estimate["timing_source"])
    wall_label = "待估算" if wall is None else f"约 {format_duration(wall)}（{source}）"
    lines = [
        f"{compiled.name} · 编译完成",
        f"{len(compiled.points)} 个扫描点 × {compiled.shots} 次 "
        f"{compiled.averaging_mode} 平均 = {estimate['total_shots']} 个 shot",
        f"已知硬件时序合计  {format_duration(estimate['known_hardware_s'])}",
        f"预计运行总耗时    {wall_label}",
    ]
    for name, camera in compiled.metadata.get("camera_plans", {}).items():
        lines.append(
            f"相机 {name}：{camera['total_frames']} 次触发，"
            f"{camera['total_images']} 张图像，{camera['total_clear']} 次 Clear"
        )
    for call in estimate["calls"]:
        cost = call["seconds_per_call"]
        label = (
            f"（约 {format_duration(call['count'] * cost)}）"
            if cost is not None
            else ""
        )
        lines.append(f"  [{call['id']}] {call['name']} × {call['count']}{label}")
    if estimate["runtime_native_prefixes"]:
        lines.append(
            "原生准备阶段耗时由运行测得："
            + "、".join(estimate["runtime_native_prefixes"])
        )
    if estimate["runtime_native_tails"]:
        lines.append(
            "原生收尾阶段耗时由运行测得：" + "、".join(estimate["runtime_native_tails"])
        )
    if wall is None:
        lines.append("初始化、主机等待及回调耗时可由同配置的运行记录或手动参考估算。")
    return "\n".join(lines)
