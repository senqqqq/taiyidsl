"""Exercise the public session workflow without any hardware endpoints."""

import json
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_camera_worker import experiment
from test_host_calls import scan

from examples.host_call_demo import demo_lab
from taiyidsl import LabConfig
from taiyidsl.runtime import _session, worker_env
from taiyidsl.runtime.camera_client import ImageCapClient


@pytest.mark.parametrize("mode", ["cyclic", "sequential"])
def test_virtual_replay_does_not_call_instruments_or_export(
    tmp_path, monkeypatch, mode
):
    monkeypatch.chdir(tmp_path)
    lab = replace(demo_lab(), emulation=True)
    monkeypatch.setattr(worker_env, "launch", lambda *a, **kw: pytest.fail("worker"))
    with lab.connect() as session:
        calls = []
        exp = scan(mode, lambda *a, **kw: calls.append(a), scope="chunk", chunked=True)
        compiled = session.compile(exp)
        assert compiled.sha256 == lab.compile(exp).sha256
        monkeypatch.setattr(type(compiled), "export", lambda *a: pytest.fail("export"))
        events = []
        receipt = session.run(compiled, progress=events.append)
        assert receipt["skipped_host_calls"] == len(list(compiled.preview_host_calls()))
        assert not calls
        assert receipt["completed_shots"] == [
            {"point": p, "shot": s} for p, s in compiled.execution_order()
        ]
        assert events[-1]["execution_mode"] == receipt["execution_mode"] == "emulation"
        assert events[-1]["percent"] == 100
        assert receipt["hardware_executed"] is False
        assert receipt["measurement_data"] is None
        path = Path(receipt["run_dir"]) / "execution_receipt.json"
        assert json.loads(path.read_text()) == receipt
        assert not (tmp_path / "output/hardware_sessions").exists()
        assert not (tmp_path / "output/run_timing").exists()
    with pytest.raises(RuntimeError, match="closed"):
        session.run(compiled)


def test_emulation_camera_is_only_a_plan(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ImageCapClient, "local_service", lambda: pytest.fail("camera"))
    lab = replace(demo_lab(), emulation=True)
    with lab.connect() as session:
        compiled = session.compile(experiment())
        profile = compiled.camera_plan("science")["profile"]
        session.connect_camera("science", profile=profile)
        result = session.run(compiled)
        assert result["camera_plans"]["science"] == {
            "total_frames": 2,
            "total_images": 2,
            "total_clear": 0,
        }
        assert "camera_receipt" not in result
        assert result["hardware_status"] == "not_run"
        with pytest.raises(ValueError, match="camera clients"):
            session.run(compiled, cameras={"science": object()})


def test_session_and_run_names_are_reserved_even_with_a_frozen_clock(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    clock = SimpleNamespace(now=lambda: datetime(2026, 12, 25, 21, 48, 29, 317))
    monkeypatch.setattr(_session, "datetime", clock)
    lab = LabConfig(demo_lab().setup)
    with lab.connect() as first, lab.connect() as second:
        assert first.session_id == "session_20261225_214829"
        assert second.session_id == "session_20261225_214829_02"
        compiled = first.compile(experiment())
        a = first.run(compiled)
        b = first.run(compiled)
        assert a["session_id"] == b["session_id"] == first.session_id
        assert a["run_id"] == "run_20261225_214829_000317"
        assert b["run_id"] == a["run_id"] + "_02"
        for result in (a, b):
            assert Path(result["session_dir"]) == first.directory
            assert Path(result["run_dir"]) == first.directory / result["run_id"]
