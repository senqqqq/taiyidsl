"""Display-only phase terms for compiled Spectrum RF pulses."""

from __future__ import annotations

import math


def _nominal_gate(compiled, event, pulse):
    """Match the base X/Y gate of a square RF RB pulse to its qubit snapshot."""
    metadata = getattr(compiled, "metadata", {})
    if metadata.get("basis") not in ("XY", "XVZ") or not metadata.get("circuits"):
        return None
    params = event.params
    q = getattr(compiled, "qubits", {}).get(params.get("qubit"))
    if q is None or pulse["envelope"]["kind"] != "square":
        return None
    snapshot = q.to_dict()
    if event.signal != snapshot.get("signals", {}).get("rf"):
        return None
    rf = snapshot["parameters"].get("rf", {})
    if (
        params["frequency"] != rf.get("frequency")
        or pulse.get("phase_steps")
        or pulse.get("phase_modulation")
    ):
        return None
    rotations = [
        angle
        for key, angle in (("pi", 180), ("pi2", 90))
        if params.get("requested_duration_s") is not None
        and params["requested_duration_s"] == rf.get(f"{key}_duration")
        and params["amplitude"] == rf.get(f"{key}_amplitude")
    ]
    if len(rotations) != 1 or params.get("requested_phase") is None:
        return None
    base = math.degrees(params["requested_phase"])
    for index, axis in enumerate(("X", "Y", "−X", "−Y")):
        if abs(math.remainder(base - index * 90, 360)) < 1e-8:
            return f"{axis}{rotations[0]}°"
    return None


def _endpoints(pulse):
    """Analytic phases at sample zero and the *exclusive* pulse endpoint."""
    evolution = pulse["phase_evolution"]
    carrier = evolution["carrier_phase_rad"]
    scale = pulse["phase_scale"]
    start = pulse["phase_rad"] + scale * evolution["modulation_start_rad"]
    end = (
        pulse["phase_rad"]
        + (evolution["carrier_end_phase_rad"] - carrier)
        + scale * evolution["modulation_end_rad"]
    )
    for step in pulse.get("phase_steps", ()):
        if step["sample"] == 0:
            start += step["delta_rad"]
        if step["sample"] < pulse["duration_samples"]:
            end += step["delta_rad"]
    return start, end


def pulse_phases(compiled, point, pulses):
    """Match logical axes by ID and compare only contiguous pulses per output.

    Each invocation covers one card in one triggered region of one point.
    A viewport or an execution-axis offset never changes the predecessor.
    """
    events = {
        key: event
        for event in getattr(point, "logical_events", ())
        if event.kind in ("play", "trigplay")
        for key in event.logical_ids
    }
    result = [{} for _ in pulses]
    previous = {}
    for index, pulse in sorted(
        enumerate(pulses), key=lambda item: item[1]["start_sample"]
    ):
        if pulse["duration_samples"] <= 0:
            continue
        channel = pulse["channel"]
        before = previous.pop(channel, None)
        # Arbitrary sample values can encode their own phase or padding.
        if pulse["envelope"]["kind"] == "sampled" or not pulse.get("phase_evolution"):
            continue
        start, end = _endpoints(pulse)
        fields = result[index]
        fields["rf_start_rad"] = start
        fields["carrier_rad"] = pulse["phase_evolution"]["carrier_phase_rad"]
        event = next(
            (events[k] for k in pulse.get("logical_id", ()) if k in events), None
        )
        if event is not None:
            fields["gate_rad"] = event.params.get("phase")
            gate = _nominal_gate(compiled, event, pulse)
            if gate:
                fields["nominal_gate"] = gate
        if pulse["amplitude"] != 0:
            if before and before[0] == pulse["start_sample"]:
                fields["previous_rad"] = before[1]
                fields["jump_rad"] = math.remainder(start - before[1], math.tau)
            previous[channel] = pulse["start_sample"] + pulse["duration_samples"], end
    return result
