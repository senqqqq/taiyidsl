"""Exercise deferred Python calls through the same session used in the lab."""

import io
import json
import threading
from collections import Counter
from dataclasses import replace

import pytest

from examples.host_call_demo import demo_lab, demo_session
from taiyidsl import CompileError, Experiment, Qubit, SweepParameter, trig, us
from taiyidsl.compiler.store import restore_compiled
from taiyidsl.runtime.host_call_protocol import receive_run


def scan(mode, record, *, scope="global", xs=(10, 20), chunked=False, calls=True):
    q = Qubit("q0")
    x = SweepParameter("bias", xs, "")
    t = SweepParameter("duration", [1, 2, 3], "us")
    exp = Experiment("test_host_calls", [q])
    if calls:
        exp.call(record, "start")
    with exp.average(2, mode=mode, scope=scope):
        if calls:
            exp.call(record, "pass")
        with exp.sweep(x):
            if calls:
                exp.call(record, "bias", x)
            with exp.sweep(t, chunk_size=2 if chunked else None):
                if calls:
                    exp.call(record, "shot", x, width=t)
                with exp.realtime():
                    trig(q.readout, width=t)
    return exp


@pytest.mark.parametrize("mode", ["cyclic", "sequential"])
def test_public_session_runs_each_scope_in_order_twice(tmp_path, monkeypatch, mode):
    monkeypatch.chdir(tmp_path)
    lab = demo_lab()
    actual = []
    thread = threading.get_ident()

    def record(*args, **kwargs):
        assert threading.get_ident() == thread
        actual.append((list(args), kwargs))

    compiled = lab.compile(scan(mode, record))
    preview = list(compiled.preview_host_calls())
    compiled.export(tmp_path / "preview")
    assert actual == []
    bare = lab.compile(scan(mode, record, calls=False))
    assert list(bare.execution_order()) == list(compiled.execution_order())
    assert bare.points == compiled.points
    cyclic = mode == "cyclic"
    assert Counter(row["args"][0] for row in preview) == {
        "start": 1,
        "pass": 2 if cyclic else 1,
        "bias": 4 if cyclic else 2,
        "shot": 12,
    }
    expected = [(["start"], {})]
    for batch in range(2 if cyclic else 1):
        expected.append((["pass"], {}))
        for x in [10, 20]:
            expected.append((["bias", x], {}))
            for width in (1e-6, 2e-6, 3e-6):
                expected.extend(
                    [(["shot", x], {"width": width})] * (1 if cyclic else 2)
                )
    assert [(row["args"], row["kwargs"]) for row in preview] == expected
    with demo_session(lab) as session:
        assert actual == []
        for n in (1, 2):
            receipt = session.run(compiled)
            assert receipt["execution_mode"] == "demo"
            assert actual == expected * n
            assert receipt["completed_shots"] == [
                {"point": p, "shot": s} for p, s in compiled.execution_order()
            ]


@pytest.mark.parametrize(
    "mode,scope,trace",
    [
        ("cyclic", "global", (["pass"] + ["bias", 1, 2, 3] * 2) * 2),
        ("sequential", "global", ["pass"] + ["bias", 1, 1, 2, 2, 3, 3] * 2),
        (
            "cyclic",
            "chunk",
            (["pass", "bias", 1, 2] * 2 + ["pass", "bias", 3] * 2) * 2,
        ),
        (
            "sequential",
            "chunk",
            (["pass", "bias", 1, 1, 2, 2] + ["pass", "bias", 3, 3]) * 2,
        ),
    ],
)
def test_chunk_scope_and_duplicate_axis_indices(
    tmp_path, monkeypatch, mode, scope, trace
):
    monkeypatch.chdir(tmp_path)
    lab = demo_lab()
    actual = []

    def record(name, *args, width=None):
        if name in {"bias", "shot"}:
            assert args == (10,)
        actual.append(name if width is None else width / 1e-6)

    compiled = lab.compile(scan(mode, record, scope=scope, xs=(10, 10), chunked=True))
    with demo_session(lab) as session:
        receipt = session.run(compiled)
    assert actual == ["start", *trace]
    assert len(receipt["completed_shots"]) == 12


def test_root_and_failure_precede_kernel_submission(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    lab = demo_lab()
    error = RuntimeError("bias failed to settle")
    observed = []

    def record(name, *args, **kwargs):
        log = (session.directory / "worker.log").read_text().splitlines()
        if name == "start":
            assert "initialize_devices" not in log
        elif name == "shot":
            assert "initialize_devices" in log
            count = sum(line.startswith("kernel_") for line in log)
            observed.append(count)
            if count == 2:
                raise error

    compiled = lab.compile(scan("cyclic", record))
    with demo_session(lab) as session:
        with pytest.raises(RuntimeError, match="bias failed to settle") as caught:
            session.run(compiled)
        assert caught.value is error
        assert "point=2, shot=0" in error.__notes__[0]
        assert observed == [0, 1, 2]
        receipt = json.loads(
            next(session.directory.glob("run_*/execution_receipt.json")).read_text()
        )
        assert receipt["completed_shots"] == [
            {"point": 0, "shot": 0},
            {"point": 1, "shot": 0},
        ]
        assert receipt["status"] == "failed"


def test_scope_transaction_pairing_and_argument_snapshot():
    q = Qubit("q0")
    x = SweepParameter("x", [10], "")
    y = SweepParameter("y", [12], "us")
    options = {"values": [1]}
    exp = Experiment("paired", [q])
    with pytest.raises(RuntimeError):
        with exp.average(1):
            exp.call(print, "discard")
            raise RuntimeError()
    exp.call(print, options)
    with exp.average(2), exp.sweep((x, y)):
        exp.call(print, x, args=(y, {"axis": "literal"}))
        exp.call(print, x)
        with exp.realtime():
            with pytest.raises(ValueError, match="outside realtime"):
                exp.call(print)
            trig(q.readout, width=y)
        with pytest.raises(ValueError, match="precede"):
            exp.call(print)
    options["values"].append(2)
    compiled = demo_lab().compile(exp)
    options["values"].append(3)
    calls = list(compiled.preview_host_calls())
    assert [c["id"] for c in calls] == [0, 1, 2, 1, 2]
    assert calls[0]["args"] == [{"values": [1, 2]}]
    assert calls[1]["kwargs"]["args"] == (12e-6, {"axis": "literal"})
    with pytest.raises(ValueError, match="Missing exp.call binding"):
        from taiyidsl.host_calls import bound_calls

        bound_calls(replace(compiled, _call_bindings=()))
    bad = Experiment("unbound", [q])
    bad.call(print, y)
    with bad.average(1), bad.sweep(y), bad.realtime():
        trig(q.readout, width=y)
    with pytest.raises(CompileError, match="Unbound exp.call parameter y"):
        demo_lab().compile(bad)
    with pytest.raises(CompileError, match="cannot replay exp.call"):
        demo_lab().compile_stream(exp, directory="unused")


def test_duplicate_request_and_lost_ack_do_not_repeat_callback():
    compiled = demo_lab().compile(scan("cyclic", print))
    first = {
        "event": "host_call",
        "run_id": "r",
        "sequence": 1,
        "site": 0,
        "point": None,
        "shot": None,
    }
    calls = []

    def invoke(site, point, shot):
        calls.append(site["name"])

    with pytest.raises(RuntimeError, match="differs from compiled order"):
        receive_run("r", compiled, invoke, lambda _: first, io.StringIO())
    assert calls == ["print"]

    class BrokenAck(io.StringIO):
        def flush(self):
            raise BrokenPipeError("lost acknowledgement")

    with pytest.raises(BrokenPipeError):
        receive_run("r", compiled, invoke, lambda _: first, BrokenAck())
    assert calls == ["print", "print"]


def test_no_sweep_and_single_outer_axis():
    q = Qubit("q0")
    exp = Experiment("no_sweep", [q])
    with exp.average(3):
        exp.call(print)
        with exp.realtime():
            trig(q.readout, width=us)
    assert [
        (r["point"], r["shot"]) for r in demo_lab().compile(exp).preview_host_calls()
    ] == [(0, 0), (0, 1), (0, 2)]
    c = demo_lab().compile(scan("cyclic", print, xs=(10,)))
    assert sum(e["args"][0] == "bias" for e in c.preview_host_calls()) == 2


def test_session_runs_disk_artifact_without_callbacks(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    lab = demo_lab()
    compiled = lab.compile(scan("sequential", None, calls=False))
    exported = compiled.export(tmp_path / "no_calls")
    saved = json.loads(exported["compiled"].read_text(encoding="utf-8"))
    assert saved["host_execution_plan"]["schema_version"] == 1
    assert "calls" not in saved["host_execution_plan"]
    restored = restore_compiled(saved, lab.to_dict())
    assert list(restored.preview_host_calls()) == []

    with demo_session(lab) as session:
        receipt = session.run(restored)
    assert receipt["completed_shots"] == [
        {"point": point, "shot": shot} for point in range(6) for shot in range(2)
    ]
