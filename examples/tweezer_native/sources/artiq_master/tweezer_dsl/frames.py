"""从已完成的 image_cap 归档校验、配对 pre/post；不重新编号、不改写原始图。"""

import json
from pathlib import Path


def image_pairs(run_directory, *, expected_experiment="rf_probe2_eom"):
    """返回每发的扫描坐标、身份和图像路径；缺帧、重复或错位时拒绝分析。"""
    root = Path(run_directory)
    receipt = json.loads((root / "execution_receipt.json").read_text(encoding="utf-8"))
    capture = receipt["camera_receipt"]
    manifest_file = root / capture["manifest"]
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    if receipt["hardware_status"] != "completed" or any(
        entry["run_id"] != receipt["run_id"]
        or entry["status"] != "complete"
        or entry["experiment"] != expected_experiment
        or entry.get("association") != "ordered_count_matched"
        or entry.get("uncertain_from") is not None
        for entry in (capture, manifest)
    ):
        raise ValueError("Incomplete or uncertain Probe2 archive")
    shots = receipt["completed_shots"]
    count = len(shots)
    if not count or (
        capture["received_frames"],
        capture["clear_frames"],
        capture["saved_images"],
    ) != (3 * count, count, 2 * count):
        raise ValueError("Expected one clear and two images per completed shot")
    raw = manifest_file.parent / manifest["raw_directory"]
    pairs, names, seen = [], set(), set()
    layout = [("clear", "clear"), ("pre", "image"), ("post", "image")]
    with (manifest_file.parent / manifest["frame_index"]).open(
        encoding="utf-8"
    ) as ledger:
        for index, shot in enumerate(shots):
            key = shot["point"], shot["shot"]
            if key in seen:
                raise ValueError(f"Duplicate completed shot {key}")
            seen.add(key)
            pair = {"run_id": receipt["run_id"], "point": key[0], "shot": key[1]}
            for slot, (label, kind) in enumerate(layout):
                line = ledger.readline()
                if not line:
                    raise ValueError(f"Missing {label} for {key}")
                row = json.loads(line)
                f = row["planned"]
                if slot == 0:
                    pair["attempt"] = shot.get("attempt") or f["attempt"]
                    pair["coordinates"] = f["coordinates"]
                expected = 3 * index + slot + 1
                if (
                    row["sequence"] != expected
                    or row["observed"]["received_index"] != expected
                    or (f["point"], f["shot"]) != key
                    or f["attempt"] != pair["attempt"]
                    or f["coordinates"] != pair["coordinates"]
                    or (f["slot"], f["label"], f["kind"]) != (slot, label, kind)
                ):
                    raise ValueError(f"Frame mismatch at {key}, slot {slot}")
                if kind == "clear":
                    continue  # 保留账本位置，但不要求清帧有 TIFF。
                name = row["raw_candidate"]
                if (
                    Path(name).name != name
                    or name in names
                    or not (raw / name).is_file()
                ):
                    raise ValueError(f"Missing or duplicate image for {key}: {name}")
                names.add(name)
                pair[label] = raw / name
            pairs.append(pair)
        if ledger.readline():
            raise ValueError("Unexpected extra frame")
    return pairs
