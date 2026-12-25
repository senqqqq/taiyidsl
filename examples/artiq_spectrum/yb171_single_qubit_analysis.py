"""Conditional bright-site statistics for paired image_cap fluorescence images."""

import json
import warnings
from collections import defaultdict
from pathlib import Path

import matplotlib
import numpy as np
import pandas as pd
from PIL import Image
from scipy.optimize import OptimizeWarning, curve_fit
from scipy.signal import lombscargle

from taiyidsl.results.rb_analysis import analyze_rb
from taiyidsl.results.rb_results import RBCounts

matplotlib.use("Agg")
from matplotlib import pyplot as plt


def _json(path):
    return json.loads(Path(path).read_bytes())


def _coordinates(rect):
    if len(rect) != 4 or any(type(v) is not int for v in rect):
        raise ValueError("ROI must contain four integer TIFF pixel coordinates")
    x0, y0, x1, y1 = rect
    if not (0 <= x0 < x1 and 0 <= y0 < y1):
        raise ValueError(f"Invalid (x0, y0, x1, y1) ROI {rect}")
    return x0, y0, x1, y1


def _site_masks(sites):
    if not sites:
        raise ValueError("At least one calibrated site is required")
    signals = {site: _coordinates(cal["signal"]) for site, cal in sites.items()}
    masks = {}
    for site, cal in sites.items():
        bg = bx, by, ex, ey = _coordinates(cal["background"])
        keep = np.ones((ey - by, ex - bx), dtype=bool)
        for x0, y0, x1, y1 in signals.values():
            x0, y0, x1, y1 = max(x0, bx), max(y0, by), min(ex, x1), min(ey, y1)
            if x0 < x1 and y0 < y1:
                keep[y0 - by : y1 - by, x0 - bx : x1 - bx] = False
        limits = np.broadcast_to(cal["threshold"], (2,)).astype(float)
        if not keep.any() or not np.isfinite(limits).all():
            raise ValueError(
                f"Site {site} needs usable background pixels and thresholds"
            )
        masks[site] = (signals[site], bg, keep, limits)
    return masks


def _classify(path, identity, masks, exposure):
    with Image.open(path) as tiff:
        meta = json.loads(tiff.tag_v2[270])
        recorded = meta["camera_sequence"]
        if any(recorded.get(k) != v for k, v in identity.items()):
            raise ValueError(f"TIFF identity differs from frame_index: {path}")
        pixels = np.asarray(tiff)
        if tiff.n_frames != 1 or pixels.ndim != 2 or pixels.dtype.kind not in "ui":
            raise ValueError(f"Expected a single monochrome integer TIFF: {path}")
        white = meta.get("white_level")
        if white is None and "bit_depth" in meta:
            white = 2 ** int(meta["bit_depth"]) - 1
        if white is None or not 0 < white <= np.iinfo(pixels.dtype).max:
            raise ValueError(f"Missing or inconsistent sensor saturation level: {path}")
        classified = {}
        for site, (signal, bg, keep, limits) in masks.items():
            x0, y0, x1, y1 = signal
            bx, by, ex, ey = bg
            if max(x1, ex) > tiff.width or max(y1, ey) > tiff.height:
                raise ValueError(
                    f"Site {site} exceeds stored image {tiff.size}: {path}"
                )
            roi = pixels[y0:y1, x0:x1]
            background = pixels[by:ey, bx:ex][keep]
            level = float(np.median(background))
            counts = float(roi.sum(dtype=float) - roi.size * level)
            valid = bool(roi.max() < white and background.max() < white)
            classified[site] = (
                level,
                counts,
                valid,
                valid and counts >= limits[exposure],
            )
    return classified


def _archive(folder, fixed, masks, labels, expected, clear_first):
    receipt_path = folder / "execution_receipt.json"
    receipt = _json(receipt_path)
    capture = receipt["camera_receipt"]
    run_id = receipt["run_id"]
    manifest_path = folder / capture["manifest"]
    manifest = _json(manifest_path)
    if receipt.get("hardware_status") != "completed" or any(
        src.get("run_id") != run_id
        or src.get("status") != "complete"
        or src.get("association") != "ordered_count_matched"
        or src.get("uncertain_from") is not None
        for src in (capture, manifest)
    ):
        raise ValueError(
            f"Run {run_id} lacks a completed, count-matched camera archive"
        )
    experiment = manifest["experiment"]
    if capture["experiment"] != experiment or (
        expected is not None and expected != experiment
    ):
        raise ValueError(f"Unexpected experiment in archive {run_id}: {experiment!r}")
    index = manifest_path.parent / manifest["frame_index"]
    raw = manifest_path.parent / manifest["raw_directory"]
    groups = defaultdict(dict)
    attempts = defaultdict(set)
    coords = {}
    sequences, paths = set(), set()
    shots = receipt["completed_shots"]
    if clear_first and (
        capture["received_frames"],
        capture["clear_frames"],
        capture["saved_images"],
    ) != (3 * len(shots), len(shots), 2 * len(shots)):
        raise ValueError("Expected clear, pre and post for every completed shot")
    for line_no, line in enumerate(index.read_text("utf-8").splitlines()):
        entry = json.loads(line)
        planned, seq = entry["planned"], entry["sequence"]
        p, s, a, label = (planned[k] for k in ("point", "shot", "attempt", "label"))
        if any(
            type(v) is not int or v < low
            for v, low in ((p, 0), (s, 0), (a, 1), (seq, 1))
        ):
            raise ValueError(f"Invalid point/shot/attempt/sequence in {index}")
        if clear_first:
            # Keep the original sequence and slot for TIFF identity checks.
            ordinal, slot = divmod(line_no, 3)
            if (
                ordinal >= len(shots)
                or (p, s) != (shots[ordinal]["point"], shots[ordinal]["shot"])
                or seq != line_no + 1
                or entry["observed"]["received_index"] != seq
                or planned["slot"] != slot
            ):
                raise ValueError(f"Unexpected frame order at {index}:{line_no + 1}")
            if slot == 0:
                if (label, planned["kind"]) != ("clear", "clear"):
                    raise ValueError(f"Missing clear for point {p}, shot {s}")
                clear_identity = (a, planned["coordinates"])
                sequences.add(seq)
                continue
            if (a, planned["coordinates"]) != clear_identity:
                raise ValueError(f"Frame does not match clear for point {p}, shot {s}")
        filename = entry["raw_candidate"]
        pair = groups[p, s, a]
        if (
            planned["kind"] != "image"
            or label not in labels
            or planned["slot"] != labels.index(label) + int(clear_first)
            or label in pair
            or seq in sequences
            or filename in paths
            or Path(filename).name != filename
        ):
            raise ValueError(
                f"Duplicate or unexpected camera frame in {index}: {(p, s, a, label)}"
            )
        if coords.setdefault(p, planned["coordinates"]) != planned["coordinates"]:
            raise ValueError(f"Conflicting coordinates for point {p} in {index}")
        sequences.add(seq)
        paths.add(filename)
        attempts[p, s].add(a)
        identity = {
            k: planned[k]
            for k in (
                "point",
                "shot",
                "attempt",
                "label",
                "slot",
                "kind",
                "coordinates",
            )
        }
        pair[label] = (raw / filename, dict(identity, run_id=run_id, sequence=seq))
    expected_count = manifest["saved_images"] + (len(shots) if clear_first else 0)
    if sequences != set(range(1, expected_count + 1)):
        raise ValueError(
            f"Frame index sequence/count differs from camera archive: {index}"
        )
    accepted = {}
    for shot in shots:
        key = (shot["point"], shot["shot"])
        choices = attempts.get(key, set())
        selected = shot.get("attempt")
        if selected is None and len(choices) == 1:
            selected = next(iter(choices))
        if selected not in choices or key in accepted:
            raise ValueError(
                f"Missing or ambiguous accepted attempt for {run_id} {key}"
            )
        accepted[key] = selected
    if not accepted or set(accepted) != set(attempts):
        raise ValueError(f"Frame keys differ from completed shots for {run_id}")

    rows = []
    for (point, shot), attempt in sorted(accepted.items()):
        frames = groups[point, shot, attempt]
        if set(frames) != set(labels):
            raise ValueError(
                f"Missing pre/post frame for {(run_id, point, shot, attempt)}"
            )
        if any(k in coords[point] and coords[point][k] != v for k, v in fixed.items()):
            raise ValueError(f"Fixed coordinates conflict with point {point}")
        pre, post = [frames[label] for label in labels]
        before = _classify(*pre, masks, 0)
        after = _classify(*post, masks, 1)
        for site in masks:
            bkg0, counts0, valid0, loaded = before[site]
            bkg1, counts1, valid1, bright = after[site]
            paired = valid0 and valid1
            rows.append(
                dict(
                    **(coords[point] | fixed),
                    run_id=run_id,
                    point=point,
                    shot=shot,
                    attempt=attempt,
                    site=site,
                    pre_path=str(pre[0]),
                    post_path=str(post[0]),
                    pre_background=bkg0,
                    post_background=bkg1,
                    pre_counts=counts0,
                    post_counts=counts1,
                    pre_valid=valid0,
                    post_valid=valid1,
                    pre_loaded=loaded if valid0 else None,
                    post_bright=bright if valid1 else None,
                    paired=paired,
                    loaded=loaded,
                    eligible=bool(paired and loaded),
                    bright=bool(paired and loaded and bright),
                )
            )
    source = dict(
        run_id=run_id,
        experiment=experiment,
        receipt=str(receipt_path),
        frame_index=str(index),
        manifest=str(manifest_path),
        camera_plan=manifest.get("plan_path"),
        camera_plan_sha256=manifest.get("plan_sha256"),
        compiled=str(folder / "compiled.json")
        if (folder / "compiled.json").is_file()
        else None,
        fixed_coordinates=fixed,
        hardware_executed=receipt.get("hardware_executed"),
        execution_mode=receipt.get("execution_mode"),
        simulated=manifest.get("readback", {}).get("simulated"),
    )
    return rows, source


def _probabilities(table):
    n, k = table["eligible"], table["bright"]
    n = n.where(n > 0)
    p = k / n
    z = 1.959963984540054
    center = (p + z * z / (2 * n)) / (1 + z * z / n)
    radius = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return table.assign(
        p_bright=p, lo95=(center - radius).clip(0, 1), hi95=(center + radius).clip(0, 1)
    )


def _counts(rows, keys):
    return _probabilities(
        rows.groupby(keys, as_index=False, sort=True).agg(
            observations=("eligible", "size"),
            valid_pairs=("paired", "sum"),
            pre_loaded=("loaded", "sum"),
            eligible=("eligible", "sum"),
            bright=("bright", "sum"),
        )
    )


def _pool(points, axes):
    return _probabilities(
        points.groupby(list(axes), as_index=False, sort=True)[
            ["eligible", "bright"]
        ].sum()
    )


AXES = {
    "spectroscopy": ("frequency_hz",),
    "length_rabi": ("duration_s",),
    "amplitude_rabi": ("amplitude",),
    "chevron": ("detuning_hz", "duration_s"),
    "ramsey": ("dark_s",),
    "ramsey_2d": ("detuning_hz", "dark_s"),
    "echo": ("total_dark_s",),
    "error_amplification": ("amplitude", "pairs"),
    "rb": ("depth", "sequence_id"),
    "return": ("pairs", "driven"),
}


def _fit_model(model, x, y, sigma, guesses, bounds):
    best = None
    for guess in guesses:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", OptimizeWarning)
                pars, cov = curve_fit(
                    model,
                    x,
                    y,
                    p0=guess,
                    bounds=bounds,
                    sigma=sigma,
                    absolute_sigma=True,
                    maxfev=12000,
                )
        except (RuntimeError, ValueError, OptimizeWarning, FloatingPointError):
            continue
        chi2 = float(np.sum(((y - model(x, *pars)) / sigma) ** 2))
        if np.isfinite(cov).all() and (best is None or chi2 < best[0]):
            best = chi2, pars, cov
    if best is None:
        raise ValueError("No well-conditioned fit converged.")
    chi2, pars, cov = best
    dof = len(y) - len(pars)
    if dof <= 0:
        raise ValueError(
            "More populated coordinates are required to estimate residuals."
        )
    constant = np.average(y, weights=sigma**-2)
    improvement = float(np.sum(((y - constant) / sigma) ** 2) - chi2)
    if improvement < 9:
        raise ValueError(
            "Modulation is indistinguishable from a constant at the count noise level."
        )
    errors = np.sqrt(np.diag(cov) * max(1.0, chi2 / dof))
    return (
        pars,
        errors,
        {"chi_squared": chi2, "dof": dof, "delta_chi2_vs_constant": improvement},
    )


def _rabi_fringe(x, baseline, contrast, pi):
    return baseline + contrast * np.cos(np.pi * x / pi)


def _one_dimensional(frame, kind, axis, ax):
    x = frame[axis].to_numpy(float)
    y = frame["p_bright"].to_numpy(float)
    sigma = (frame.hi95.to_numpy() - frame.lo95.to_numpy()) / 3.919927969
    if len(x) < 5 or np.ptp(x) <= 0:
        raise ValueError(
            "At least five distinct populated scan coordinates are required."
        )
    span = np.ptp(x)
    baseline, amplitude = float(np.mean(y)), float(np.ptp(y) / 2)
    step = np.diff(x).min() / span
    # Work on an order-one x scale so the covariance is stable for µs and MHz axes.
    origin = x.min() if kind == "spectroscopy" else 0.0
    u = (x - origin) / span
    if kind == "spectroscopy":

        def model(t, b, c, center, width):
            return b + c * np.exp(-0.5 * ((t - center) / width) ** 2)

        keys = ("baseline", "contrast", "center_hz", "width_hz")
        scale = np.array([1, 1, span, span])
        guesses = [
            (baseline, sign * amplitude, u[i], w)
            for sign, i in ((1, np.argmax(y)), (-1, np.argmin(y)))
            for w in (0.08, 0.25)
        ]
        bounds = ([0, -1, u.min(), step / 3], [1, 1, u.max(), 2])
        note = "Symmetric Gaussian central peak or dip; width is an empirical sigma."
        target = 2
    elif kind in ("length_rabi", "amplitude_rabi"):
        model = _rabi_fringe
        unit = "s" if kind == "length_rabi" else "amplitude"
        keys = ("baseline", "contrast", "pi_" + unit)
        scale = np.array([1, 1, span])
        guesses = [
            (baseline, s * amplitude, p)
            for s in (1, -1)
            for p in np.geomspace(step * 1.01, 1.45, 12)
        ]
        bounds = ([0, -1, step], [1, 1, 1.5])
        note = "Resonant rectangular drive with rotation proportional to pulse area."
        target = 2
    elif kind == "echo":

        def model(t, b, c, decay):
            return b + c * np.exp(-t / decay)

        keys = ("baseline", "contrast", "T2_s")
        scale = np.array([1, 1, span])
        guesses = [
            (y[-1], (y[0] - y[-1]) * f, t) for f in (0.7, 1.0) for t in (0.1, 0.5, 2.0)
        ]
        bounds = ([0, -1, step / 4], [1, 1, 20])
        note = "Single exponential Hahn envelope versus total free-evolution time."
        target = 2
    else:
        if len(x) < 7:
            raise ValueError(
                "A detuned Ramsey fit needs at least seven populated dark times."
            )

        def model(t, b, c, freq, phase, decay):
            return b + c * np.cos(2 * np.pi * freq * t + phase) * np.exp(-t / decay)

        keys = ("baseline", "contrast", "abs_detuning_hz", "phase_rad", "T2_star_s")
        scale = np.array([1, 1, 1 / span, 1, span])
        upper = 0.5 / np.median(np.diff(u))
        frequencies = np.linspace(0.15, upper, 500)
        power = lombscargle(u, y - baseline, 2 * np.pi * frequencies)
        peaks = []
        for i in np.argsort(power)[::-1]:
            f = frequencies[i]
            if all(abs(f - v) > 0.45 for v in peaks):
                peaks.append(f)
            if len(peaks) == 4:
                break
        guesses = []
        for f in peaks:
            angle = 2 * np.pi * f * u
            c, s = np.linalg.lstsq(
                np.column_stack((np.cos(angle), np.sin(angle))),
                y - baseline,
                rcond=None,
            )[0]
            guesses.extend(
                (baseline, min(0.95, np.hypot(c, s)), f, np.arctan2(-s, c), t)
                for t in (0.3, 1.5)
            )
        bounds = ([0, 0, 0.1, -2 * np.pi, step / 4], [1, 1, upper, 2 * np.pi, 20])
        note = "Damped cosine with exponential Ramsey envelope and absolute detuning."
        target = 4
    pars, errors, quality = _fit_model(model, u, y, sigma, guesses, bounds)
    if kind == "spectroscopy":
        if (
            not u.min() + errors[target] < pars[target] < u.max() - errors[target]
            or errors[target] > 0.2
        ):
            raise ValueError(
                "The resonance center is unresolved or outside the sampled line."
            )
    elif errors[target] >= pars[target] / 2 or pars[target] > bounds[1][target] * 0.99:
        raise ValueError(
            "The pulse area or decay time is unresolved on this scan range."
        )
    if abs(pars[1]) <= 2 * errors[1]:
        raise ValueError("The fitted contrast is unresolved.")
    line = np.linspace(x.min(), x.max(), 400)
    if ax is not None:
        ax.plot(line, model((line - origin) / span, *pars), color="C1")
    values = pars * scale
    if kind == "spectroscopy":
        values[target] += origin
    result = dict(
        status="fit",
        model=note,
        parameters=dict(zip(keys, values, strict=True)),
        standard_errors=dict(zip(keys, errors * scale, strict=True)),
        **quality,
    )
    if kind in ("length_rabi", "amplitude_rabi"):
        key = keys[target].replace("pi_", "pi2_")
        result["parameters"][key] = values[target] / 2
        result["standard_errors"][key] = errors[target] * scale[target] / 2
    return result


def _rb(frame, axes, ax, bright_is_return):
    depth, seq = axes
    valid = frame.dropna(subset=["p_bright"])
    mean = valid.groupby(depth)["p_bright"].agg(["mean", "sem"])
    ax.errorbar(
        mean.index,
        mean["mean"],
        yerr=mean["sem"].fillna(0),
        fmt="o",
        label="Equal sequence weight",
    )
    if not bright_is_return:
        raise ValueError(
            "A calibrated bright return channel is required for the RB return fit."
        )
    if len(valid) != len(frame) or valid.groupby(depth)[seq].nunique().min() < 2:
        raise ValueError("Each sampled depth needs multiple loaded random sequences.")
    # Include between-sequence variation and the finite conditional sample size.
    shot_se = (valid.hi95 - valid.lo95) / 3.919927969
    floor = (shot_se**2).groupby(valid[depth]).sum() ** 0.5 / valid.groupby(
        depth
    ).size()
    weight = 1 / np.maximum(mean["sem"], floor) ** 2
    constant = np.average(mean["mean"], weights=weight)
    if np.sum(weight * (mean["mean"] - constant) ** 2) < 9:
        raise ValueError("RB depth means are indistinguishable from a constant.")
    records = []
    for row in frame.to_dict("records"):
        m, s = row[depth], row[seq]
        if int(m) != m or int(s) != s:
            raise ValueError("RB requires integer Clifford depth and sequence ID.")
        n, k = int(row["eligible"]), int(row["bright"])
        records.append(RBCounts(int(m), int(s), "reference", ("spin",), (k, n - k)))
    rb = analyze_rb(records, bootstrap_samples=80, seed=136)
    fit = rb["fits"]["reference"]
    x = np.linspace(mean.index.min(), mean.index.max(), 200)
    if (
        "increasing_decay" in fit["quality_flags"]
        or "single_exponential_fit_is_poor" in fit["quality_flags"]
    ):
        raise ValueError(
            "Sequence averages do not support a decreasing single-exponential RB fit."
        )
    intervals = rb["bootstrap"]["statistical_intervals"]
    if rb["bootstrap"]["status"] != "passed":
        raise ValueError("Too few sequence-cluster bootstrap fits converged.")
    ax.plot(x, fit["A"] * fit["alpha"] ** x + fit["B"])
    return dict(
        status="fit",
        model="A * p**m + B; equal random-sequence weight within depth",
        parameters={
            "A": fit["A"],
            "p": fit["alpha"],
            "B": fit["B"],
            "conditional_EPC": fit["epc"],
        },
        intervals95=intervals,
        depth_means=fit["probabilities"],
        depths=fit["lengths"],
        bootstrap=rb["bootstrap"],
    )


def _error_amplification(frame, axes, ax):
    a, n = axes
    for count, part in frame.groupby(n):
        ax.plot(part[a], part.p_bright, ".-", label=f"{count:g} pairs")
    ax.legend()
    if 0 not in frame[n].values or frame[n].nunique() < 2:
        raise ValueError("Measured zero-pair control and nonzero pairs are required.")
    full = frame.dropna(subset=["p_bright"])
    zero = full[full[n] == 0]
    if zero.empty:
        raise ValueError("The zero-pair reference has no loaded sites.")
    ref = float(zero.bright.sum() / zero.eligible.sum())
    bounds_a = full[a].min(), full[a].max()
    if bounds_a[0] <= 0 or bounds_a[0] == bounds_a[1]:
        raise ValueError(
            "The positive-amplitude sweep must bracket the nominal pi amplitude."
        )
    amp = full[a].to_numpy()
    pairs = full[n].to_numpy()
    y = full.p_bright.to_numpy()
    yerr = (full.hi95 - full.lo95).to_numpy() / 3.919927969

    def model(coords, offset, visibility, pi):
        drive, length = coords
        return offset + visibility * np.sin(2 * np.pi * length * (drive / pi - 1))

    guesses = [
        (ref, 0.45 * s, guess) for s in (1, -1) for guess in np.linspace(*bounds_a, 9)
    ]
    pars, errors, quality = _fit_model(
        model,
        (amp, pairs),
        y,
        yerr,
        guesses,
        ([0, -1, bounds_a[0]], [1, 1, bounds_a[1]]),
    )
    if (
        abs(pars[1]) < 2 * errors[1]
        or not bounds_a[0] + errors[2] < pars[2] < bounds_a[1] - errors[2]
    ):
        raise ValueError(
            "The zero-pair crossing is unresolved in the sampled amplitudes."
        )
    ax.axvline(pars[2], ls="--", color="0.35")
    return dict(
        status="fit",
        model="Fixed X(pi/2) followed by N pairs of same-phase X(pi); "
        "fit common offset + C sin(2 pi N (amplitude / pi_amplitude - 1)).",
        parameters={"baseline": pars[0], "contrast": pars[1], "pi_amplitude": pars[2]},
        standard_errors={
            "baseline": errors[0],
            "contrast": errors[1],
            "pi_amplitude": errors[2],
        },
        zero_pair_p_bright=ref,
        zero_pair_eligible=int(zero.eligible.sum()),
        **quality,
    )


def _return_control(frame, axes, ax):
    pairs, driven = axes
    if set(frame[driven]) != {0, 1} or 0 not in set(frame[pairs]):
        raise ValueError(
            "Clock return needs driven/dark conditions and a zero-pair reference."
        )
    branches = []
    for drive, group in frame.groupby(driven):
        branch = group.set_index(pairs)
        ax.errorbar(
            branch.index,
            branch.p_bright,
            fmt="o-",
            label="Driven" if drive else "Equal-time dark",
        )
        branches.append(branch)
    ax.legend()
    dark, pulse = branches
    if not dark.index.equals(pulse.index):
        raise ValueError(
            "Driven and equal-time dark conditions must match at every pair count."
        )
    comparisons = []
    for n in dark.index:
        ref, data = dark.loc[n], pulse.loc[n]
        if np.isfinite(ref.p_bright) and np.isfinite(data.p_bright):
            difference = float(data.p_bright - ref.p_bright)
            # Newcombe difference interval using the two Wilson score intervals.
            lo = difference - np.hypot(
                data.p_bright - data.lo95, ref.hi95 - ref.p_bright
            )
            hi = difference + np.hypot(
                data.hi95 - data.p_bright, ref.p_bright - ref.lo95
            )
            comparisons.append(
                {"pairs": int(n), "difference": difference, "interval95": [lo, hi]}
            )
        else:
            comparisons.append(
                {"pairs": int(n), "difference": None, "interval95": None}
            )
    return dict(
        status="control_comparison",
        model="Driven minus equal-duration dark conditional bright fractions",
        driven_minus_dark=comparisons,
    )


def _plot_and_fit(points, kind, axes, bright_is_return):
    pooled = _pool(points, axes)
    fig, ax = plt.subplots(figsize=(6.4, 4), layout="constrained")
    ax.set(xlabel=axes[0], ylabel="Conditional bright fraction")
    try:
        if kind in ("chevron", "ramsey_2d"):
            grid = pooled.pivot(index=axes[1], columns=axes[0], values="p_bright")
            m = ax.pcolormesh(
                grid.columns.to_numpy(float),
                grid.index.to_numpy(float),
                np.ma.masked_invalid(grid.to_numpy()),
                shading="nearest",
                vmin=0,
                vmax=1,
            )
            label = fig.colorbar(m, ax=ax)
            label.set_label("Conditional bright fraction")
            ax.set_ylabel(axes[1])
            summary = dict(
                status="map", axes=list(axes), populated=int(grid.count().sum())
            )
        elif kind == "rb":
            summary = _rb(pooled, axes, ax, bright_is_return)
        elif kind == "error_amplification":
            summary = _error_amplification(pooled, axes, ax)
        elif kind == "return":
            summary = _return_control(pooled, axes, ax)
        else:
            valid = pooled.dropna(subset=["p_bright"])
            ax.errorbar(
                valid[axes[0]],
                valid.p_bright,
                fmt="o",
                yerr=np.maximum(
                    0, [valid.p_bright - valid.lo95, valid.hi95 - valid.p_bright]
                ),
            )
            summary = _one_dimensional(valid, kind, axes[0], ax)
    except ValueError as error:
        summary = dict(status="unresolved", reason=str(error))
    if kind not in ("chevron", "ramsey_2d"):
        ax.set_ylim(-0.05, 1.05)
    ax.set_title(kind.replace("_", " "))
    return fig, summary


def _site_fits(rows, kind, axes):
    fits = []
    for site, counts in rows.groupby("site"):
        if len(axes) != 1:
            continue
        populated = _pool(counts, axes).dropna(subset=["p_bright"])
        try:
            fit = _one_dimensional(populated, kind, axes[0], None)
            result = {"status": "fit", **fit["parameters"]}
            result.update({f"{k}_se": v for k, v in fit["standard_errors"].items()})
        except ValueError as error:
            result = {"status": "unresolved", "reason": str(error)}
        fits.append({"site": site, **result})
    return pd.DataFrame(fits)


def plot_site(result, site):
    """Plot one site's measured scan from an analyze_run result, including 2D maps."""
    points = result["sites"]
    selected = points[points["site"] == site]
    if selected.empty:
        raise KeyError(f"Unknown site {site!r}")
    info = result["summary"]
    figure, _ = _plot_and_fit(
        selected, info["kind"], info["axes"], info["bright_is_return"]
    )
    figure.axes[0].set_title(f"{site} · {info['kind']}")
    return figure


def analyze_run(
    run_dir,
    sites,
    *,
    kind,
    axes=None,
    pre="pre",
    post="post",
    clear_first=False,
    expected_experiment=None,
    bright_is_return=True,
    output=None,
):
    """Reduce raw TIFFs from a completed run and save counts, a plot and fit.json.

    Set clear_first=True for ordered Probe2 ledgers with one discarded clear
    and two saved images per shot. No TIFF is expected for the clear trigger.
    The signal and background rectangles in each site calibration use native
    TIFF (x0,y0,x1,y1) pixels with exclusive stops. All signal regions are
    excluded from local median backgrounds. The threshold is a background-
    subtracted ROI sum in ADU, shared or specified as (pre, post). A clipped
    signal or background invalidates that exposure for just the affected site.

    The denominator requires a loaded pre site and valid pre and post pixels.
    Optical loss and a dark spin state can both be classified dark. Set
    bright_is_return only if preparation and spin-selective readout associate
    the recovered state with a bright final site. Counting always reports
    measured brightness. The intervals are nominal binomial Wilson intervals
    across eligible site observations and do not model common shot noise.

    For experiments split across runs, pass a list of (run_dir, fixed_coords)
    pairs and an explicit output directory. The receipt selects each accepted
    attempt. Multiple candidates need an explicit attempt in completed_shots.
    """
    if kind not in AXES or pre == post:
        raise ValueError(
            "Select a supported experiment kind and two distinct frame labels"
        )
    axes = AXES[kind] if axes is None else tuple(axes)
    if len(axes) != len(AXES[kind]) or len(set(axes)) != len(axes):
        raise ValueError(f"Expected {len(AXES[kind])} distinct axes for {kind}")
    if isinstance(run_dir, (str, Path)):
        folder = Path(run_dir).resolve()
        runs = [(folder, {})]
        output = folder / "single_qubit_analysis" if output is None else Path(output)
    else:
        runs = [(Path(folder).resolve(), dict(fixed)) for folder, fixed in run_dir]
        if not runs or output is None:
            raise ValueError(
                "A list of runs requires an explicit analysis output directory"
            )
        output = Path(output)
    rows, sources = [], []
    masks = _site_masks(sites)
    seen = set()
    for folder, fixed in runs:
        records, source = _archive(
            folder, fixed, masks, (pre, post), expected_experiment, clear_first
        )
        if source["run_id"] in seen:
            raise ValueError(f"Repeated run_id: {source['run_id']}")
        seen.add(source["run_id"])
        rows.extend(records)
        sources.append(source)
    shots = pd.DataFrame(rows)
    if not set(axes) <= set(shots) or shots[list(axes)].isna().any().any():
        raise ValueError(f"Missing scan coordinates for {axes} in camera frame index")
    point_keys = ["run_id", "point", *axes]
    site_counts = _counts(shots, [*point_keys, "site"])
    points = _counts(shots, point_keys)
    figure, summary = _plot_and_fit(points, kind, axes, bright_is_return)
    summary.update(
        kind=kind,
        axes=list(axes),
        frame_labels=[pre, post],
        clear_first=clear_first,
        sites=sites,
        sources=sources,
        bright_is_return=bright_is_return,
        observable="P(post bright | pre loaded, pre and post valid)",
        count_intervals="95% Wilson for independent site observations",
        fit_error_model="Weighted local standard errors; RB resamples sequences",
    )
    output.mkdir(parents=True, exist_ok=True)
    try:
        figure.savefig(output / "scan.png", dpi=145)
    finally:
        plt.close(figure)
    shots.to_csv(output / "shots.csv", index=False)
    site_counts.to_csv(output / "sites.csv", index=False)
    points.to_csv(output / "points.csv", index=False)
    site_fits = _site_fits(site_counts, kind, axes)
    if not site_fits.empty:
        site_fits.to_csv(output / "site_fits.csv", index=False)
    (output / "fit.json").write_text(
        json.dumps(
            summary,
            indent=2,
            allow_nan=False,
            default=lambda v: v.item() if isinstance(v, np.generic) else list(v),
        ),
        encoding="utf-8",
    )
    return {
        "shots": shots,
        "sites": site_counts,
        "site_fits": site_fits,
        "points": points,
        "summary": summary,
        "plot": output / "scan.png",
    }
