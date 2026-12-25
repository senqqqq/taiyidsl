"""只做离线编译。按本机设备表解析通道，不使用真实 core 地址或卡序列号。"""

import argparse
import os
from pathlib import Path
from runpy import run_path

from taiyidsl import DeviceSetup, LabConfig
from tweezer_dsl.native import MASTER
from tweezer_dsl.rf import build_rf


def offline_lab():
    db_file = os.getenv("TAIYIDSL_DEVICE_DB", MASTER / "device_db.py")
    db = run_path(str(db_file))["device_db"]
    db["core"]["arguments"]["host"] = None
    # 混合后端需要一个 Spectrum 组；本示例没有 AWG 波形，也不发 TTL20。
    descriptor = {
        "backend": "artiq_spectrum",
        "instruments": {
            "core": {"kind": "artiq", "device": "core"},
            "card": {"kind": "spectrum", "device": "offline"},
        },
        "channels": {
            "rf_gate": {"instrument": "core", "device": "ttl_RF_Gate_Trig"},
            "unused": {"instrument": "card", "channel": 0},
        },
        "signals": {"rf_gate": "rf_gate", "unused": "unused"},
        "sync_groups": {
            "gates": {
                "cards": ["card"],
                "triggers": {"card": "ttl20"},
                "output_basis": "setpoints_only",
            }
        },
    }
    spec_db = {
        "offline": {
            "model": "M4i.6631-x8",
            "serial_number": "OFFLINE_ONLY",
            "active_channels": [0],
            "sample_rate_hz": 1_250_000_000,
            "clock_policy": "internal_pll_bench",
            "output_range_mv": 500,
            "trigger_latency_samples": 64,
        }
    }
    setup = DeviceSetup.from_descriptor(descriptor, device_db=db, spec_db=spec_db)
    return LabConfig(setup, qubits=[], emulation=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", type=Path, help="可选：将默认扫描导出至一个新目录")
    args = parser.parse_args()
    compiled = offline_lab().compile(build_rf())
    plan = compiled.camera_plan("science")
    print(
        len(compiled.points),
        "points;",
        plan["total_shots"],
        "shots;",
        plan["total_clear"],
        "clear;",
        plan["total_images"],
        "science frames",
    )
    print([(f["label"], f["width_s"]) for f in plan["points"][0]["frames"]])
    if args.export:
        args.export.mkdir(parents=True, exist_ok=False)
        print(compiled.export(args.export)["source"])
