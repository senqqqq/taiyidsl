"""Local wall-clock references from successful runs with comparable inputs."""

import hashlib
import json
import math
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from ._artifact_io import canonical_bytes
from .dsl._serialization import json_value


def _timing_path(compiled, execution_mode):
    backend = compiled.provenance["backend"]

    def schedule(node):
        params = node["params"]
        if node["kind"] == "average" and backend["name"] == "artiq":
            # Pure ARTIQ has no bank swaps. Shot/callback costs are per occurrence.
            params = {k: v for k, v in params.items() if k not in {"shots", "mode"}}
        return [node["kind"], params, [schedule(n) for n in node["children"]]]

    # Notebook source paths change across kernels. Match the control program,
    # callable sites, physical setup and calibration independently of those paths.
    identity = {
        "format": 1,
        "name": compiled.name,
        "backend": backend,
        "execution_mode": execution_mode,
        "setup": compiled.setup.to_dict(),
        "signal_map": compiled.signal_map.to_dict(),
        "metadata": json_value(compiled.metadata),
        "parameters": compiled.parameters,
        "qubits": compiled.provenance.get("qubits"),
        "schedule": schedule(compiled.ir),
        "calls": [
            {k: v for k, v in site.items() if k != "source"}
            for site in compiled.host_execution_plan.get("calls", ())
        ],
    }
    key = hashlib.sha256(canonical_bytes(identity)).hexdigest()
    return Path.cwd() / "output" / "run_timing" / f"{key}.json"


def read_timing(compiled, *, execution_mode="hardware"):
    """Return the most recent matching profile, or None on a cold start."""
    try:
        if not (Path.cwd() / "output/run_timing").is_dir():
            return None
        path = _timing_path(compiled, execution_mode)
        record = json.loads(path.read_text(encoding="utf-8"))
        profile = record["timing"]
        values = [profile["overhead_s"], profile["shot_overhead_s"]]
        values.extend(profile["call_seconds"].values())
        if record["execution_mode"] == execution_mode and all(
            type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in values
        ):
            return profile
    except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError):
        pass
    return None


def save_timing(compiled, execution_mode, profile):
    """Publish a complete reference atomically, also across concurrent sessions."""
    path = _timing_path(compiled, execution_mode)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = canonical_bytes({"execution_mode": execution_mode, "timing": profile})
    stream = NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            stream.write(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
