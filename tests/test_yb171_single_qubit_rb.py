"""Check the tutorial's emitted Clifford words against the public RB catalogue."""

import numpy as np
import pytest
from test_rb_clifford import IDENTITY, X, Y, Z, sequence_matrix

from examples.artiq_spectrum.yb171_single_qubit_rb import XVZ, XY, emit_rf_word
from taiyidsl import Qubit, Square, clifford_catalog, section


def rotation(axis, angle):
    return np.cos(angle / 2) * IDENTITY - 1j * np.sin(angle / 2) * axis


@pytest.mark.parametrize("table", [XY, XVZ], ids=["xy", "xvz"])
@pytest.mark.parametrize("role", ["rf", "clock"])
def test_emitted_word_matches_indexed_clifford(table, role):
    q = Qubit(
        "q0",
        signals={"rf": "q0.rf", "clock": "q0.clock"},
        parameters={"rf": {"frame": "spin"}, "clock": {"frame": "optical"}},
    )
    pi_pulse, half_pulse = Square(2e-6), Square(1e-6)
    assert len(table) == 24 and table[0] == ()
    for index, (word, entry) in enumerate(zip(table, clifford_catalog(1), strict=True)):
        with section("word") as body:
            emit_rf_word(q, word, pi_pulse, half_pulse, role=role)
        physical, frame = IDENTITY, 0.0
        for operation in body.to_node().children:
            if operation.kind == "shift_phase":
                assert operation.params["frame"] == q.drive_frame(role)
                frame += operation.params["angle"]
            else:
                assert operation.kind == "play"
                assert operation.params["signal"] == q.signal(role)
                pulse = operation.params["pulse"]
                axis = np.cos(frame + pulse.phase) * X + np.sin(frame + pulse.phase) * Y
                angle = np.pi * pulse.duration / pi_pulse.duration
                physical = rotation(axis, angle) @ physical
        # A virtual Rz(theta) shifts the drive frame by -theta. Undo the
        # final coordinate change to compare the complete logical unitary.
        logical = rotation(Z, -frame) @ physical
        target = sequence_matrix(entry.gates, 1)
        overlap = abs(np.trace(target.conj().T @ logical)) / 2
        assert overlap == pytest.approx(1, abs=1e-12), index
