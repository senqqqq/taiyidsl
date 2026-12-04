"""Published bench: Run All is offline; both gate variants retain their timing."""

import json
import math
import os
from pathlib import Path
from unittest.mock import Mock

import matplotlib.pyplot as plt
import pytest

from taiyidsl import LabConfig

BENCH = (
    Path(__file__).resolve().parents[1]
    / "examples/artiq_spectrum/dual_ttl_bench_zh.ipynb"
)


def check_pair(compiled, *, gap_samples, second_phase):
    (group,) = [
        event.params
        for event in compiled.points[0].physical_events
        if event.kind == "spectrum_program"
    ]
    assert group["trigger_devices"] == {"spcm0": "ttl20", "spcm1": "ttl21"}
    for name, channel, freq in [("spcm0", 0, 200_000), ("spcm1", 1, 400_000)]:
        a, b = group["cards"][name]["program"]["pulses"]
        assert a["channel"] == b["channel"] == channel
        assert a["duration_samples"] == b["duration_samples"] == 62_500
        assert a["frequency_hz"] == b["frequency_hz"] == freq
        assert b["start_sample"] - a["start_sample"] - a["duration_samples"] == (
            gap_samples
        )
        assert b["phase_rad"] - a["phase_rad"] == pytest.approx(second_phase)


def test_published_bench_run_all_and_both_frame_layouts(monkeypatch):
    monkeypatch.setattr(
        LabConfig, "connect", lambda self: pytest.fail("unexpected I/O")
    )
    monkeypatch.setattr(plt, "show", lambda: None)
    monkeypatch.chdir(BENCH.parent)
    ns = {}
    for cell in json.loads(BENCH.read_text(encoding="utf-8"))["cells"]:
        if cell["cell_type"] != "code":
            continue
        assert cell["execution_count"] is None and not cell["outputs"]
        exec(compile("".join(cell["source"]), str(BENCH), "exec"), ns)
        if cell["id"] == "inputs":  # Never import a developer's private device DB.
            ns["config_file"] = BENCH.with_name("dual_ttl_bench.example.json")
    plt.close(ns["fig"])
    assert ns["lab"].emulation
    assert ns["CONNECT_CAMERA"] is ns["RUN_CAMERA"] is ns["CLOSE_CAMERA"] is False
    assert ns["RUN_EXPERIMENT"] is False
    check_pair(ns["compiled"], gap_samples=0, second_phase=math.pi / 2)
    single = ns["cam_compiled"]
    ns["SINGLE_FRAME"] = False
    multi = ns["lab"].compile(ns["build_experiment"]())
    for compiled, shots, labels in [
        (single, 1, ["after_gate"]),
        (multi, 2, ["before_gate", "after_gate"]),
    ]:
        check_pair(compiled, gap_samples=6_250, second_phase=0)
        plan = compiled.camera_plan("science")
        assert (plan["total_shots"], plan["total_images"]) == (
            shots,
            shots * len(labels),
        )
        (point,) = plan["points"]
        assert [f["label"] for f in point["frames"]] == labels
        assert all(f["width_s"] == pytest.approx(100e-6) for f in point["frames"])
        profile = plan["profile"]
        assert profile["roi"] == [0, 0, 4096, 2304]
        assert (profile["backend"], profile["binning"], profile["readout_speed"]) == (
            "dcam",
            1,
            2,
        )


def test_live_cells_reserve_once_run_separately_and_release(monkeypatch):
    cells = {
        c["id"]: "".join(c["source"])
        for c in json.loads(BENCH.read_text(encoding="utf-8"))["cells"]
    }
    lab = Mock()
    session = lab.connect.return_value
    session.run.side_effect = [
        {
            "hardware_status": "test",
            "camera_receipt": {"saved_images": 1, "manifest": m},
        }
        for m in ("first", "second")
    ]
    ns = dict(
        ROOT=BENCH.parents[2],
        os=os,
        lab=lab,
        cam_compiled=object(),
        cam_profile={},
        plan={"total_frames": 1, "profile": {}},
    )
    # Never probe the workstation's optional local DCAM check in this test.
    monkeypatch.setenv("QUEST_DSL_URL", "http://example.invalid")

    def enable(cell, switch):
        src = cells[cell].replace(f"{switch} = False", f"{switch} = True", 1)
        exec(compile(src, str(BENCH), "exec"), ns)

    enable("quest-session-open", "CONNECT_CAMERA")
    with pytest.raises(RuntimeError, match="已有相机会话"):
        enable("quest-session-open", "CONNECT_CAMERA")
    lab.connect.assert_called_once_with()
    session.connect_camera.assert_called_once_with("science", profile=ns["cam_profile"])
    ns["plan"]["total_frames"] = 4
    with pytest.raises(ValueError, match="min_rearm_s"):
        enable("camera-live", "RUN_CAMERA")
    session.run.assert_not_called()
    ns["plan"]["total_frames"] = 1
    for manifest in ("first", "second"):
        enable("camera-live", "RUN_CAMERA")
        assert ns["archive"]["manifest"] == manifest
    assert session.run.call_count == 2
    session.run.assert_called_with(ns["cam_compiled"])
    enable("quest-session-close", "CLOSE_CAMERA")
    session.close.assert_called_once_with()
    assert ns["cam_session"] is None
