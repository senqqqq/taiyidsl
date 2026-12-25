"""在独立 Nix 环境对受信任的本机导出物做断开连接的编译，不运行实验。"""

import argparse
import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import patch

import artiq
from artiq.coredevice import spi2, ttl
from artiq.coredevice.comm_kernel import CommKernelDummy
from artiq.language import core as timeline
from artiq.language.environment import ProcessArgumentManager
from artiq.master.databases import DeviceDB
from artiq.master.worker_db import DeviceManager
from numpy import int64

MASTER = Path(__file__).resolve().parents[1] / "artiq_master"


class MockClock:
    """解释这套 Probe2 操作中的直接并行设备调用；不模拟实际 RTIO 余量。"""

    def __init__(self):
        self.now = self.depth = 0
        self.branches = []
        self.camera = []

    def take_time_mu(self, dt):
        self.now += int(dt)

    def take_time(self, dt):
        self.now += round(dt / 1e-9)

    def set_time_mu(self, t):
        self.now = int(t)

    def get_time_mu(self):
        return int64(self.now)

    def enter_parallel(self):
        self.branches.append([self.depth, self.now, self.now])

    def exit(self):
        self.now = self.branches.pop()[2]

    def output(self, addr, value):
        if addr >> 8 == 5:
            self.camera.append((self.now, value))

    def run(self, fn, args, kwargs):
        branch = bool(self.branches) and self.depth == self.branches[-1][0]
        if branch:
            self.now = self.branches[-1][1]
        self.depth += 1
        result = fn.artiq_embedded.function(*args, **kwargs)
        self.depth -= 1
        if branch:
            self.branches[-1][2] = max(self.now, self.branches[-1][2])
        return result


def verify_driver_timing(exp, plan):
    """用真实 AD9910/SPI/TTL 驱动的 Python 实现和虚拟时钟验证时间合约。"""
    clock = MockClock()
    atoms = exp._native_atoms
    stage = plan["metadata"]["native_artiq"]["points"][0]
    frames = plan["metadata"]["camera_plans"]["science"]["points"][0]["frames"]
    assert isinstance(exp.core.comm, CommKernelDummy)
    with (
        patch.object(timeline, "_time_manager", clock),
        patch.object(exp.core, "run", clock.run),
        patch.object(spi2, "rtio_output", clock.output),
        patch.object(ttl, "rtio_output", clock.output),
    ):
        for fine in range(8):
            atoms.AOM_556_Probe_Low.sync_data.io_update_delay = fine
            atoms.AOM_556_Probe_High.sync_data.io_update_delay = 7 - fine
            clock.now = 0
            prep = stage["timed"][0]
            atoms.state_prep(*prep["args"])
            assert clock.now == prep["duration_mu"]
            for clear in (False, True):
                clock.now = fine
                clock.camera.clear()
                atoms.image(clear)
                edges = clock.camera
                assert [level for _, level in edges] == [1, 0] * (2 if clear else 1)
                for i, frame in enumerate(frames[:2] if clear else frames[2:]):
                    assert edges[2 * i + 1][0] - edges[2 * i][0] == round(
                        frame["width_s"] * 1e9
                    )
            clock.now = fine
            ramp = stage["suffix"][0]
            atoms.ramp_and_settle(*ramp["args"])
            assert clock.now - fine == ramp["duration_mu"]
    return {
        "rtio": "mock",
        "io_update_mu": list(range(8)),
        "prep_mu": prep["duration_mu"],
        "ramp_and_settle_mu": ramp["duration_mu"],
        "frame_width_s": [f["width_s"] for f in frames],
    }


def check(folder, device_db):
    # 不提供虚拟 scheduler；若组件仍然依赖它，构造就应失败。
    db = DeviceDB(str(device_db))
    dev = db.get_device_db()
    for name, desc in list(dev.items()):
        if not isinstance(desc, str) and (
            desc["type"] != "local"
            or not desc["module"].startswith("artiq.coredevice.")
        ):
            del dev[name]
    dev["core"]["arguments"].update(host=None, analyzer_proxy=None)
    dm = DeviceManager(db)
    sys.path.insert(0, str(MASTER))
    plan = json.loads((folder / "compiled.json").read_text())
    if not plan["metadata"]["native_artiq"]["points"][0].get("tail"):
        raise ValueError("Expected an explicit Probe2 readout tail")
    spec = importlib.util.spec_from_file_location(
        "check_probe2", folder / "experiment.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    args = ProcessArgumentManager({})
    exp = mod.GeneratedExperiment((dm, None, args, {}))
    args.check_unprocessed_arguments()
    exp.prepare()
    exp._validate_target()
    assert isinstance(exp.core.comm, CommKernelDummy)
    assert not hasattr(exp._native_atoms, "scheduler")
    for key, value in plan["parameters"]["mot"].items():
        assert getattr(exp._native_atoms, key) == value, key
    # 不编译 120 份相同结构：取零宽、暗对照、最短正宽、最长和非粗时钟对齐点。
    points = plan["points"]
    indices = {0, len(points) - 1}
    if "duration_s" in points[0]["coordinates"]:
        widths = [round(q["coordinates"]["duration_s"] * 1e9) for q in points]
        indices = {0, widths.index(max(widths))}
        if any(widths):
            indices.add(widths.index(min(w for w in widths if w)))
        for test in (
            lambda i: widths[i] == 0,
            lambda i: widths[i] % 8 != 0,
            lambda i: points[i]["physical_events"],
        ):
            indices.add(next((i for i in range(len(points)) if test(i)), 0))
    entries = [
        "initialize_devices",
        *(f"point_{i}" for i in sorted(indices)),
        "finalize_native_session",
    ]
    results = {}
    for entry in entries:
        elf = exp.core.compile(getattr(type(exp), entry), [exp], {})[1]
        if not elf.startswith(b"\x7fELF"):
            raise ValueError(f"No ELF for {entry}")
        results[entry] = {"bytes": len(elf), "sha256": hashlib.sha256(elf).hexdigest()}
    return {
        "artiq": artiq.__version__,
        "hardware_executed": False,
        "connection": "CommKernelDummy",
        "source_sha256": hashlib.sha256(
            (folder / "artiq/experiment.py").read_bytes()
        ).hexdigest(),
        "mot_parameters": len(plan["parameters"]["mot"]),
        "points": len(points),
        "compiled": results,
        "driver_timing": verify_driver_timing(exp, plan),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--device-db", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(check(args.folder.resolve(), args.device_db.resolve()), indent=2))
