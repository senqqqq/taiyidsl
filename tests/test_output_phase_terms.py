"""RF gate axes, carrier and adjacent phase changes in the native viewer."""

import math

import pytest
from test_spectrum_phase_modes import phase_lab, sequence
from test_waveform_pulse_coloring import REPLAY, _node

from taiyidsl import (
    Experiment,
    PolynomialPhase,
    Qubit,
    Square,
    delay,
    ns,
    play,
    rz,
    shift_phase,
    us,
)
from taiyidsl.reporting.output_simulator import _payload
from taiyidsl.reporting.pulse_phase import pulse_phases


def _rf_rb(basis):
    q = Qubit(
        "q",
        signals={"rf": "q.rf"},
        parameters={
            "rf": dict(
                frequency=200000,
                pi_duration=64 * us,
                pi2_duration=32 * us,
                pi_amplitude=0.25,
                pi2_amplitude=0.25,
                frame="spin",
            )
        },
    )
    exp = Experiment("rf", [q], metadata={"basis": basis, "circuits": [{}]})
    half = Square(32 * us, frequency=200000, amplitude=0.25)
    full = Square(64 * us, frequency=200000, amplitude=0.25)
    with exp.average(1), exp.realtime(), exp.triggered_sequence(group="g"):
        if basis == "XY":
            play(q.rf, half, phase=math.pi)
            play(q.rf, half, phase=math.pi / 2)
            play(q.rf, half, phase=-math.pi / 2)
            play(q.rf, full)
            play(q.rf, half, phase=math.pi)
        else:
            shift_phase(q.drive_frame("rf"), -math.pi / 2)
            play(q.rf, half, phase=math.pi)
    return phase_lab().compile(exp)


def _terms(payload):
    return [p["phase_terms"] for p in payload["points"][0]["cards"][0]["pulses"]]


def test_rb_axis_and_rf_start_are_distinct_and_predecessor_survives_zoom():
    compiled = _rf_rb("XY")
    data = _payload(compiled)
    compiled.assert_integrity()
    terms = _terms(data)
    assert "jump_rad" not in terms[0]
    assert [math.degrees(t["rf_start_rad"]) for t in terms] == pytest.approx(
        [180, 234, 198, 72, 180]
    )
    assert terms[1]["nominal_gate"] == "Y90°"
    assert math.degrees(terms[1]["jump_rad"]) == pytest.approx(-90)
    assert math.degrees(terms[1]["previous_rad"]) == pytest.approx(324)
    req = dict(
        entries=[dict(point=0, shot=0, ordinal=0, offset_s=0)],
        window=dict(start_s="0.000032", duration_s="0.000000016"),
    )
    for result in _node(
        {
            "payload": data,
            "requests": [{**req, "options": {"max_samples": n}} for n in (1, 1000)],
        },
        REPLAY,
    ):
        hover = next(
            row[3]
            for t in result["traces"]
            if t["meta"]["kind"] == "pulse"
            for row in t["customdata"]
            if row
        )
        for field in (
            "Nominal base gate Y90°",
            "Gate phase 90°",
            "Carrier phase 144°",
            "RF start phase 234°",
            "Phase jump -90°",
            "Previous at boundary 324°",
        ):
            assert field in hover
    first = _terms(_payload(_rf_rb("XVZ")))[0]
    assert first["nominal_gate"] == "−X90°"
    assert math.degrees(first["gate_rad"]) == pytest.approx(90)


def test_drive_shifts_and_virtual_z_coincide_without_reversing_sign_or_order():
    def body(q):
        shift_phase(q.drive_frame("rf"), -math.pi / 2)
        rz(q, math.pi / 2)
        play(q.rf, Square(400 * ns, frequency=10e6, amplitude=0.5))
        shift_phase(q.drive_frame("rf"), math.pi)

    compiled = phase_lab().compile(sequence(body))
    data = _payload(compiled)
    point = data["points"][0]
    first, last = point["frame_shifts"]
    assert compiled.points[0].origin_mu > 0
    card = point["cards"][0]
    pulse_start = card["sample0_time_s"] + (
        card["pulses"][0]["start_sample"] / card["sample_rate_hz"]
    )
    assert first["time_s"] == pytest.approx(pulse_start)
    assert first["time_s"] == point["virtual_z"][0]["time_s"] == 0
    assert first["frame_after_rad"] == pytest.approx(-math.pi / 2)
    assert _terms(data)[0]["gate_rad"] == pytest.approx(-math.pi)
    assert last["frame_after_rad"] == pytest.approx(0)
    req = dict(
        entries=[dict(point=0, shot=0, ordinal=0, offset_s=0)],
        window=dict(start_s="0", duration_s="0.00000041"),
    )
    (replay,) = _node({"payload": data, "requests": [req]}, REPLAY)
    (marker,) = [t for t in replay["traces"] if t["meta"]["kind"] == "frame_update"]
    assert marker["x"][::4] == pytest.approx([0, 0.4])
    hover = marker["customdata"][0][3]
    assert hover.index("Drive shift -90°") < hover.index("Rz(90°)")
    assert "frame 0° → -90°" in hover and "frame -90° → -180°" in hover
    assert "Drive shift 180°" in marker["customdata"][4][3]
    compiled.assert_integrity()


def test_phase_jump_uses_analytic_modulation_end_and_respects_gaps():
    def body(q):
        ramp = Square(
            400 * ns,
            frequency=10e6,
            amplitude=0.5,
            phase_modulation=PolynomialPhase((0.1, 0.3)),
        )
        plain = Square(400 * ns, frequency=10e6, amplitude=0.5)
        play(q.rf, ramp)
        play(q.rf, plain)
        delay(80 * ns)
        play(q.rf, plain)

    compiled = phase_lab(scale=-2).compile(sequence(body))
    first, second, third = _terms(_payload(compiled))
    assert first["rf_start_rad"] == pytest.approx(-0.2)
    assert second["jump_rad"] == pytest.approx(0.8)
    assert "jump_rad" not in third


def test_step_endpoint_does_not_cross_channels_or_sampled_waveforms():
    def pulse(start, channel=0, shape="square"):
        return dict(
            channel=channel,
            start_sample=start,
            duration_samples=10,
            phase_rad=0.0,
            amplitude=0.25,
            phase_scale=1,
            envelope={"kind": shape},
            phase_evolution=dict(
                carrier_phase_rad=0,
                carrier_end_phase_rad=0,
                modulation_start_rad=0,
                modulation_end_rad=0,
            ),
        )

    first = pulse(0)
    first["phase_steps"] = [dict(sample=4, delta_rad=0.5)]
    pulses = [first, pulse(0, 1), pulse(10), pulse(10, 1, "sampled"), pulse(20, 1)]
    values = pulse_phases(None, None, pulses)
    assert values[2]["jump_rad"] == pytest.approx(-0.5)
    assert not values[3]
    assert "jump_rad" not in values[4]
