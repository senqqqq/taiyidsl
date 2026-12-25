"""Live host-side progress and non-overlapping wall-clock timing for one run."""

from __future__ import annotations

import html
import sys
import threading
import time
from collections import Counter
from itertools import islice

from ..host_plan import execution_order
from ..notebook import in_notebook
from ..run_history import save_timing
from ..units import UNIT_TABLE

_LABELS = {
    "preflight": "检查运行配置",
    "exporting": "导出实验",
    "initializing": "初始化设备",
    "camera_preparing": "配置相机与归档",
    "camera_arming": "等待相机就绪",
    "camera_draining": "等待在途图像和归档回执",
    "shot_submitted": "提交当前 shot",
    "preparing": "准备当前 shot",
    "uploading": "上传设备程序",
    "arming": "准备触发",
    "waiting_ready": "等待设备就绪",
    "executing": "执行当前 shot",
    "waiting_complete": "等待设备完成",
    "shot_completed": "已确认 shot 完成",
    "finishing": "保存执行回执",
    "finalizing": "完成设备收尾",
    "completed": "运行成功",
}


def _seconds(value):
    return "待估算" if value is None else f"{value:.1f} s"


def _lines(snapshot, since_update=0.0):
    p = snapshot
    elapsed = p["elapsed_s"] + since_update
    eta = p["eta_s"]
    if eta is not None and since_update:
        eta = max(0, eta - since_update)
    percent = 100 * p["completed_shots"] // p["total_shots"]
    counts = f"{percent}% · 已完成 {p['completed_shots']}/{p['total_shots']} shot"
    where = []
    if p["point"] is not None:
        if p["averaging_mode"] == "cyclic":
            where.append(f"第 {p['shot'] + 1}/{p['shots_per_point']} 轮")
        where.append(f"扫描点 {p['point'] + 1}/{p['point_count']}")
        if p["averaging_mode"] == "sequential":
            where.append(f"本点 shot {p['shot'] + 1}/{p['shots_per_point']}")
        for axis, value in p["coordinates"].items():
            unit = p["units"].get(axis, "")
            scale = float(UNIT_TABLE[unit].value) if unit else 1
            display_unit = "µs" if unit == "us" else unit
            label = "" if unit in ("", "dimensionless") else " " + display_unit
            where.append(f"{axis}={value / scale:g}{label}")
    stage = _LABELS.get(p["stage"], p["stage"])
    if p["stage"] == "host_call":
        stage = f"执行回调 {p['call_name']}"
    if p["status"] == "failed":
        stage = f"运行失败 · {stage} · {p['error']}"
    timing = f"已用 {_seconds(elapsed)}"
    if p["status"] == "running":
        timing += f" · 预计剩余 {_seconds(eta)}"
    label = "[离线模拟] " if p.get("execution_mode") == "emulation" else ""
    return [f"{label}{p['name']} · {counts}", " · ".join(where), stage, timing]


class _CellDisplay:
    """Update one Jupyter display, including while the user callback blocks."""

    def __init__(self):
        from IPython.display import DisplayHandle

        self.handle = DisplayHandle()
        self.latest = None
        self.stop = threading.Event()
        self.thread = None

    def _render(self, *, first=False):
        from IPython.display import HTML

        snapshot, timestamp = self.latest
        delay = time.monotonic() - timestamp if snapshot["status"] == "running" else 0
        lines = [html.escape(v) for v in _lines(snapshot, delay) if v]
        bar = (
            '<progress aria-label="已完成的 shot"'
            f' value="{snapshot["completed_shots"]}"'
            f' max="{snapshot["total_shots"]}"></progress>'
        )
        body = HTML("<div>" + bar + " " + "<br>".join(lines) + "</div>")
        (self.handle.display if first else self.handle.update)(body)

    def _refresh(self):
        while not self.stop.wait(0.25):
            try:
                self._render()
            except Exception:
                return

    def __call__(self, snapshot):
        if snapshot["status"] != "running":
            self.stop.set()
            if self.thread is not None:
                self.thread.join()
        self.latest = snapshot, time.monotonic()
        if self.thread is None:
            self._render(first=True)
            self.thread = threading.Thread(target=self._refresh, daemon=True)
            self.thread.start()
        elif snapshot["status"] != "running":
            self._render()


class _TextDisplay:
    def __init__(self):
        self.next_update = 0

    def __call__(self, snapshot):
        now = time.monotonic()
        final = snapshot["status"] != "running"
        if final or now >= self.next_update:
            print(
                " | ".join(v for v in _lines(snapshot) if v),
                file=sys.stderr,
                end="\n" if final else "\r",
                flush=True,
            )
            self.next_update = now + 0.25


def _display(progress):
    if callable(progress):
        return progress
    if progress is False:
        return None
    if progress is not True and progress != "auto":
        raise ValueError("progress must be 'auto', True, False or a callable")
    if in_notebook():
        return _CellDisplay()
    return _TextDisplay() if progress is True else None


class RunProgress:
    def __init__(self, compiled, progress="auto", *, execution_mode="hardware"):
        self.started = self.changed = time.monotonic()
        self.compiled = compiled
        self.mode = execution_mode
        self.display = _display(progress)
        self.plan = compiled.host_execution_plan
        self.expected = execution_order(self.plan)
        self.estimate = compiled.estimate_duration(execution_mode=execution_mode)
        self.total = self.estimate["total_shots"]
        self.calls = self.estimate["calls"]
        self.reference = self.estimate.get("timing") or {}
        self.count = 0
        self.known_done = 0.0
        self.stage_name = "preflight"
        self.point = self.shot = self.site = None
        self.last_submitted = None
        self.status = "running"
        self.error = None
        self.callback_failed = False
        self.upload_count = 0
        self.stage_seconds = Counter()
        self.site_seconds = Counter()
        self.site_counts = Counter()
        self.shot_time = self.last_completed_time = 0.0
        self.units = {
            p["name"]: p["unit"]
            for axis in compiled.axes
            for p in (axis, *axis.get("paired_parameters", ()))
        }
        self._publish()

    def _accrue(self):
        now = time.monotonic()
        elapsed = now - self.changed
        self.changed = now
        stage = "aborting" if self.callback_failed else self.stage_name
        self.stage_seconds[stage] += elapsed
        if self.site is not None and not self.callback_failed:
            self.site_seconds[str(self.site["id"])] += elapsed
        elif self.point is not None and stage not in {
            "uploading",
            "finishing",
            "aborting",
        }:
            self.shot_time += elapsed

    def stage(self, stage, point=None, shot=None):
        self._accrue()
        if stage == "uploading":
            self.upload_count += 1
        if stage == "shot_submitted":
            self.last_submitted = {"point": point, "shot": shot}
        self.stage_name, self.point, self.shot, self.site = stage, point, shot, None
        self._publish()

    def call(self, site, point, shot, invoke):
        self._accrue()
        self.stage_name, self.point, self.shot, self.site = (
            "host_call",
            point,
            shot,
            site,
        )
        self._publish()
        try:
            result = invoke(site, point, shot)
        except BaseException:
            self._accrue()
            self.callback_failed = True
            raise
        self._accrue()
        self.site_counts[str(site["id"])] += 1
        # The request succeeded. Keep following pipe/loop time out of callback costs.
        self.stage_name = "preparing" if point is not None else "initializing"
        self.site = None
        return result

    def completed(self, point, shot):
        if next(self.expected, None) != (point, shot):
            raise RuntimeError("Worker confirmed a shot outside the compiled order")
        self._accrue()
        self.count += 1
        self.known_done += self.estimate["point_durations_s"][point]
        self.last_completed_time = self.shot_time
        self.point, self.shot, self.site = point, shot, None
        self.stage_name = "shot_completed"
        self._publish()

    def confirmed_shots(self):
        return [
            {"point": p, "shot": s}
            for p, s in islice(execution_order(self.plan), self.count)
        ]

    def validate_receipt(self, receipt):
        rows = receipt.get("completed_shots", ())
        if (
            self.count != self.total
            or len(rows) != self.count
            or any(
                (row["point"], row["shot"]) != pair
                for row, pair in zip(rows, execution_order(self.plan), strict=True)
            )
        ):
            raise RuntimeError("Execution receipt differs from the confirmed shots")

    def _eta(self, elapsed):
        if self.status != "running":
            return 0.0 if self.status == "completed" else None
        if self.mode == "emulation":
            return None
        if not self.count:
            total = self.estimate["estimated_total_s"]
            return None if total is None else max(0, total - elapsed)
        remaining = self.total - self.count
        per_shot = max(0, self.last_completed_time - self.known_done) / self.count
        prediction = self.estimate["known_hardware_s"] - self.known_done
        prediction += remaining * per_shot
        prediction -= max(0, self.shot_time - self.last_completed_time)
        fixed = elapsed - self.shot_time - sum(self.site_seconds.values())
        remaining_fixed = max(0, self.reference.get("overhead_s", 0) - fixed)
        uploads = self.estimate.get("estimated_uploads")
        if uploads is not None and self.upload_count:
            average_upload = self.stage_seconds["uploading"] / self.upload_count
            remaining_uploads = max(0, uploads - self.upload_count) * average_upload
            # The historical fixed budget already includes uploads. Use the
            # measured remaining upload cost as a floor without charging it twice.
            remaining_fixed = max(remaining_fixed, remaining_uploads)
        prediction += remaining_fixed
        for site in self.calls:
            key = str(site["id"])
            todo = site["count"] - self.site_counts[key]
            if todo:
                seconds = site.get("seconds_per_call")
                if self.site_counts[key]:
                    seconds = self.site_seconds[key] / self.site_counts[key]
                if seconds is None:
                    return None
                prediction += todo * seconds
        return max(0.0, prediction)

    def _publish(self):
        if self.display is None:
            return
        elapsed = time.monotonic() - self.started
        point = self.point
        snapshot = {
            "name": self.compiled.name,
            "execution_mode": self.mode,
            "status": self.status,
            "stage": self.stage_name,
            "point": point,
            "shot": self.shot,
            "point_count": len(self.compiled.points),
            "shots_per_point": self.plan["shots"],
            "averaging_mode": self.plan["averaging_mode"],
            "coordinates": {}
            if point is None
            else dict(self.compiled.points[point].coordinates),
            "units": self.units.copy(),
            "call_name": None if self.site is None else self.site["name"],
            "completed_shots": self.count,
            "total_shots": self.total,
            "percent": 100 * self.count / self.total,
            "elapsed_s": elapsed,
            "eta_s": self._eta(elapsed),
            "error": self.error,
        }
        try:
            self.display(snapshot)
        except Exception:
            # Rendering and optional observers cannot invalidate a hardware shot.
            self.display = None

    def timing(self):
        self._accrue()
        elapsed = self.changed - self.started
        fixed = max(0.0, elapsed - self.shot_time - sum(self.site_seconds.values()))
        return {
            "elapsed_s": elapsed,
            "completed_shots": self.count,
            "total_shots": self.total,
            "stage_seconds": dict(self.stage_seconds),
            "uploads": self.upload_count,
            "call_counts": dict(self.site_counts),
            "call_total_s": dict(self.site_seconds),
            "overhead_s": fixed,
            "shot_overhead_s": max(0, self.shot_time - self.known_done)
            / max(1, self.count),
            "call_seconds": {
                k: self.site_seconds[k] / n for k, n in self.site_counts.items() if n
            },
        }

    def finish(self, receipt):
        # Called only after the verified execution receipt has been published.
        committed = time.monotonic() - self.started
        self.status, self.stage_name, self.site = "completed", "completed", None
        self._publish()
        if self.mode == "emulation":
            return  # Simulated shots do not measure device or callback costs.
        timing = receipt["timing"]
        try:
            profile = {
                k: timing[k] for k in ("overhead_s", "shot_overhead_s", "call_seconds")
            }
            profile["overhead_s"] += max(0, committed - timing["elapsed_s"])
            mode = receipt.get("execution_mode", self.mode)
            if mode != "hardware" or receipt.get("hardware_executed") is True:
                save_timing(self.compiled, mode, profile)
        except (
            OSError,
            ValueError,
            TypeError,
            AttributeError,
            KeyError,
            OverflowError,
        ):
            # The durable execution receipt is already published.
            pass

    def fail(self, error):
        self._accrue()
        self.status, self.error = "failed", str(error)
        self._publish()
