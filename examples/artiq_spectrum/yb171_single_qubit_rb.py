"""Single-qubit Clifford words in the order used by generate_rb_sequences."""

from math import pi

from taiyidsl import clifford_catalog, play, shift_phase

XY = tuple(tuple(g.name for g in c.gates) for c in clifford_catalog(1))

# Each row is one Clifford, in execution order. Virtual Z rotations are free
# in pulse time, so each word needs at most one physical X-axis pulse.
XVZ = (
    (),
    ("x90",),
    ("xm90",),
    ("z90", "xm90", "zm90"),
    ("z90", "x90", "zm90"),
    ("x180",),
    ("x180", "z180"),
    ("zm90", "x90"),
    ("z90", "x90"),
    ("xm90", "z180"),
    ("z90", "xm90"),
    ("zm90", "xm90"),
    ("x90", "z180"),
    ("x90", "z90"),
    ("xm90", "zm90"),
    ("z90", "x90", "z90"),
    ("x90", "zm90"),
    ("xm90", "z90"),
    ("z90", "xm90", "z90"),
    ("z180",),
    ("x180", "z90"),
    ("zm90",),
    ("x180", "zm90"),
    ("z90",),
)

_PULSE_PHASE = {
    "x90": 0,
    "xm90": pi,
    "x180": 0,
    "y90": pi / 2,
    "ym90": -pi / 2,
    "y180": pi / 2,
}
_Z_ANGLE = {"z90": pi / 2, "zm90": -pi / 2, "z180": pi}


def emit_rf_word(q, word, pi_pulse, pi2_pulse, *, role="rf"):
    """Play one word on the selected drive, carrying its frame to the next word."""
    for gate in word:
        if gate in _Z_ANGLE:
            shift_phase(q.drive_frame(role), -_Z_ANGLE[gate])
        else:
            pulse = pi_pulse if gate.endswith("180") else pi2_pulse
            play(q.signal(role), pulse, phase=_PULSE_PHASE[gate])
