"""Known-count fluorescence archives and observable models for the tune-up examples."""

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from PIL import Image

from examples.artiq_spectrum import yb171_single_qubit_analysis as analysis

SITES = {
    "left": {"signal": (1, 1, 2, 2), "background": (0, 0, 3, 3), "threshold": 50},
    "right": {
        "signal": (5, 1, 6, 2),
        "background": (4, 0, 7, 3),
        "threshold": (60, 50),
    },
}


def make_archive(folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    rows = []
    run = "simulated_pairs"
    # Both sites have different local backgrounds. 4000 induces 12-bit saturation.
    trials = [
        (0, 0, 1, (0, 80), (0, 80)),  # superseded attempt
        (0, 0, 2, (80, 80), (80, 0)),
        (0, 1, 1, (80, 4000), (0, 80)),
        (0, 2, 1, (80, 0), (4000, 80)),
        (1, 0, 1, (0, 0), (80, 80)),  # empty pre frame at both sites
    ]
    for point, shot, attempt, before, after in trials:
        for slot, (label, changes) in enumerate(
            zip(("pre", "post"), (before, after), strict=True)
        ):
            image = np.tile(
                np.array([100, 100, 100, 50, 140, 140, 140], dtype=np.uint16), (3, 1)
            )
            image[1, [1, 5]] = np.minimum(4095, np.array([100, 140]) + changes)
            planned = dict(
                point=point,
                shot=shot,
                attempt=attempt,
                label=label,
                kind="image",
                slot=slot,
                coordinates={"frequency_hz": 3000 + 100 * point},
            )
            seq = len(rows) + 1
            filename = f"img_{seq}.tif"
            metadata = dict(
                white_level=4095,
                simulated=True,
                camera_sequence=dict(planned, run_id=run, sequence=seq),
            )
            Image.fromarray(image).save(
                folder / filename, tiffinfo={270: json.dumps(metadata)}
            )
            rows.append(dict(planned=planned, sequence=seq, raw_candidate=filename))
    (folder / "frames.jsonl").write_text(
        "\n".join(map(json.dumps, reversed(rows))), "utf-8"
    )
    manifest = dict(
        status="complete",
        run_id=run,
        experiment="rf_reso",
        association="ordered_count_matched",
        uncertain_from=None,
        raw_directory=str(folder),
        frame_index=str(folder / "frames.jsonl"),
        manifest=str(folder / "manifest.json"),
        saved_images=len(rows),
        readback={"simulated": True},
    )
    (folder / "manifest.json").write_text(json.dumps(manifest), "utf-8")
    receipt = dict(
        run_id=run,
        hardware_status="completed",
        hardware_executed=False,
        execution_mode="synthetic",
        camera_receipt=manifest,
        completed_shots=[
            {"point": 0, "shot": 0, "attempt": 2},
            {"point": 0, "shot": 1},
            {"point": 0, "shot": 2},
            {"point": 1, "shot": 0},
        ],
    )
    (folder / "execution_receipt.json").write_text(json.dumps(receipt), "utf-8")
    return folder


def test_pair_counts_and_zero_loading(tmp_path):
    folder = make_archive(tmp_path)
    result = analysis.analyze_run(
        folder, SITES, kind="spectroscopy", expected_experiment="rf_reso"
    )
    p = result["points"]
    assert p.eligible.tolist() == [3, 0] and p.bright.tolist() == [1, 0]
    assert p.p_bright[0] == pytest.approx(1 / 3) and np.isnan(p.p_bright[1])
    left = result["sites"].query("point==0 & site=='left'").iloc[0]
    assert (left.valid_pairs, left.pre_loaded, left.eligible, left.bright) == (
        2,
        3,
        2,
        1,
    )
    first = result["shots"].query("point==0 & shot==0")
    assert first.attempt.tolist() == [2, 2]
    assert first.pre_counts.tolist() == [80, 80] and first.post_counts.tolist() == [
        80,
        0,
    ]
    assert set(result["site_fits"].status) == {"unresolved"}
    assert result["summary"]["sources"][0]["simulated"] and result["plot"].is_file()
    assert analysis.plot_site(result, "right").axes[0].get_xlabel() == "frequency_hz"
    analysis.plt.close("all")


@pytest.mark.parametrize(
    "damage",
    [
        "ambiguous_retry",
        "missing_tiff",
        "missing_post",
        "foreign_run",
        "wrong_coordinate",
        "swapped_tiffs",
        "mixed_attempt",
        "partial_capture",
        "wrong_experiment",
        "duplicate",
    ],
)
def test_broken_acquisition_never_becomes_dark(tmp_path, damage):
    folder = make_archive(tmp_path)
    receipt_path = folder / "execution_receipt.json"
    receipt = json.loads(receipt_path.read_bytes())
    index = folder / "frames.jsonl"
    ledger = list(map(json.loads, index.read_text("utf-8").splitlines()))
    if damage == "ambiguous_retry":
        del receipt["completed_shots"][0]["attempt"]
    elif damage == "missing_tiff":
        (folder / ledger[0]["raw_candidate"]).unlink()
    elif damage == "missing_post":
        ledger.pop(0)
    elif damage == "foreign_run":
        receipt["run_id"] = "different"
    elif damage == "wrong_coordinate":
        ledger[0]["planned"]["coordinates"]["frequency_hz"] += 1
    elif damage == "swapped_tiffs":
        ledger[0]["raw_candidate"], ledger[1]["raw_candidate"] = (
            ledger[1]["raw_candidate"],
            ledger[0]["raw_candidate"],
        )
    elif damage == "mixed_attempt":
        ledger[0]["planned"]["attempt"] = 3
    elif damage == "partial_capture":
        receipt["camera_receipt"]["association"] = "uncertain"
    elif damage == "wrong_experiment":
        receipt["camera_receipt"]["experiment"] = "other"
    elif damage == "duplicate":
        ledger.append(ledger[0])
    receipt_path.write_text(json.dumps(receipt), "utf-8")
    index.write_text("\n".join(map(json.dumps, ledger)), "utf-8")
    with pytest.raises((ValueError, FileNotFoundError)):
        analysis.analyze_run(
            folder, SITES, kind="spectroscopy", expected_experiment="rf_reso"
        )
    assert not (folder / "single_qubit_analysis" / "points.csv").exists()


def model_counts(kind):
    if kind == "spectroscopy":
        x = np.linspace(1e8 - 550, 1e8 + 650, 25)
        p = 0.25 + 0.50 * np.exp(-0.5 * ((x - (1e8 + 50)) / 100) ** 2)
    elif kind == "length_rabi":
        x = np.linspace(0.00015, 0.007, 26)
        p = 0.50 + 0.38 * np.cos(np.pi * x / 0.0022)
    elif kind == "amplitude_rabi":
        x = np.linspace(0.005, 0.20, 31)
        p = 0.50 - 0.38 * np.cos(np.pi * x / 0.069)
    elif kind == "ramsey":
        x = np.linspace(0, 0.023, 71)
        p = 0.48 + 0.42 * np.cos(2 * np.pi * 280 * x + 0.2) * np.exp(-x / 0.009)
    elif kind == "echo":
        x = np.linspace(0, 0.055, 28)
        p = 0.3 + 0.6 * np.exp(-x / 0.013)
    elif kind in ("chevron", "ramsey_2d"):
        x, v = np.broadcast_arrays(
            np.linspace(-280, 280, 7)[:, None], np.linspace(0.0002, 0.005, 6)[None, :]
        )
        p = 0.5 + 0.275 * np.cos(2 * np.pi * x * v)
    elif kind == "error_amplification":
        x, v = np.broadcast_arrays(
            np.linspace(0.068, 0.092, 17)[:, None], np.array([0, 1, 2, 4])[None, :]
        )
        p = 0.51 - 0.4 * np.sin(2 * np.pi * v * (x / 0.08 - 1))
    elif kind == "return":
        x, v = np.broadcast_arrays(
            np.array([0, 1, 2, 4])[:, None], np.array([0, 1])[None, :]
        )
        p = 0.85 - 0.01 * x - 0.023 * x * v
    else:
        x, v = np.broadcast_arrays(
            np.array([0, 1, 4, 8, 16, 32])[:, None], np.arange(4)[None, :]
        )
        # Sequence-wise scatter deliberately correlates with eligible shot count.
        p = 0.47 * 0.969**x + 0.5 + 0.004 * (v - 1.5)
    axes = analysis.AXES[kind]
    frame = pd.DataFrame({axes[0]: x.reshape(-1)})
    if len(axes) == 2:
        frame[axes[1]] = v.reshape(-1)
    frame["eligible"] = (5000 + 500 * v.reshape(-1)) if kind == "rb" else 5000
    frame["bright"] = np.rint(frame.eligible * p.reshape(-1)).astype(int)
    return frame


@pytest.mark.parametrize(
    ("kind", "key", "truth"),
    [
        ("spectroscopy", "center_hz", 1e8 + 50),
        ("length_rabi", "pi_s", 0.0022),
        ("amplitude_rabi", "pi_amplitude", 0.069),
        ("ramsey", "T2_star_s", 0.009),
        ("echo", "T2_s", 0.013),
        ("error_amplification", "pi_amplitude", 0.08),
        ("rb", "p", 0.969),
        ("return", None, None),
        ("chevron", None, None),
        ("ramsey_2d", None, None),
    ],
)
def test_observable_models(kind, key, truth):
    counts = model_counts(kind)
    fig, result = analysis._plot_and_fit(counts, kind, analysis.AXES[kind], True)
    analysis.plt.close(fig)
    if key is not None:
        assert result["status"] == "fit", result
        assert result["parameters"][key] == pytest.approx(truth, rel=1e-3, abs=1e-7)
        if kind.endswith("_rabi"):
            assert result["parameters"][key.replace("pi_", "pi2_")] == pytest.approx(
                truth / 2, rel=1e-3
            )
        if kind == "rb":
            observed = (
                counts.assign(frac=counts.bright / counts.eligible)
                .groupby("depth")
                .frac.mean()
            )
            np.testing.assert_allclose(result["depth_means"], observed)
        if kind == "spectroscopy":
            assert abs(result["parameters"][key] - truth) < 1
    elif kind == "return":
        assert result["driven_minus_dark"][0]["difference"] == pytest.approx(0)
        assert result["driven_minus_dark"][-1]["difference"] == pytest.approx(
            -4 * 0.023
        )
    else:
        assert result["status"] == "map" and result["populated"] == len(counts)


def test_unresolved_fits_and_site_resonances():
    counts = model_counts("spectroscopy")
    right = counts.copy()
    right["frequency_hz"] += 42
    sites = pd.concat([counts.assign(site="left"), right.assign(site="right")])
    fits = analysis._site_fits(sites, "spectroscopy", ("frequency_hz",))
    assert fits.center_hz.diff().iloc[1] == pytest.approx(42, abs=0.02)
    counts["bright"] = 2500
    fig, r = analysis._plot_and_fit(counts, "spectroscopy", ("frequency_hz",), True)
    assert r["status"] == "unresolved" and "parameters" not in r
    analysis.plt.close(fig)
    figs, r = analysis._plot_and_fit(
        model_counts("rb"), "rb", ("depth", "sequence_id"), False
    )
    assert r["status"] == "unresolved" and "parameters" not in r
    analysis.plt.close(figs)


def test_probe2_clear_preserves_tiff_identity_and_is_not_a_dark_site(tmp_path):
    folder = make_archive(tmp_path)
    ledger = folder / "frames.jsonl"
    entries = [json.loads(line) for line in ledger.read_text().splitlines()]
    # Keep a single accepted attempt. Its images retain slots 1/2 and sequences 2/3.
    images = sorted(entries, key=lambda row: row["sequence"])[2:4]
    clear = dict(images[0]["planned"], label="clear", kind="clear", slot=0)
    rows = [dict(sequence=1, observed={"received_index": 1}, planned=clear)]
    for slot, row in enumerate(images, 1):
        seq = slot + 1
        row["planned"]["slot"] = slot
        row.update(sequence=seq, observed={"received_index": seq})
        path = folder / row["raw_candidate"]
        with Image.open(path) as im:
            meta = json.loads(im.tag_v2[270])
            meta["camera_sequence"].update(slot=slot, sequence=seq)
            pixels = im.copy()
        pixels.save(path, tiffinfo={270: json.dumps(meta)})
        rows.append(row)
    ledger.write_text("\n".join(map(json.dumps, rows)))
    receipt_path = folder / "execution_receipt.json"
    receipt = json.loads(receipt_path.read_bytes())
    receipt["completed_shots"] = receipt["completed_shots"][:1]
    manifest = receipt["camera_receipt"]
    manifest.update(received_frames=3, saved_images=2, clear_frames=1)
    (folder / "manifest.json").write_text(json.dumps(manifest))
    receipt_path.write_text(json.dumps(receipt))
    result = analysis.analyze_run(folder, SITES, kind="spectroscopy", clear_first=True)
    assert result["points"].p_bright.tolist() == [0.5]
    clear["attempt"] = 1
    ledger.write_text("\n".join(map(json.dumps, rows)))
    with pytest.raises(ValueError, match="match clear"):
        analysis.analyze_run(folder, SITES, kind="spectroscopy", clear_first=True)
