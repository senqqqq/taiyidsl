"""Configuration snapshots and receipt paths shared by eager sessions."""

import copy
from datetime import datetime
from itertools import count
from pathlib import Path


def _reserve(parent, pattern):
    # Use the laboratory host's local clock. Reserve atomically even after a
    # clock correction or when several sessions start in the same second.
    stamp = datetime.now().strftime(pattern)
    for serial in count(1):
        path = parent / (stamp if serial == 1 else f"{stamp}_{serial:02d}")
        try:
            path.mkdir(parents=True)
        except FileExistsError:
            continue
        return path


class Session:
    def __init__(self, lab):
        self.lab = copy.copy(lab)
        self.lab.setup = copy.deepcopy(lab.setup)
        self.lab.signal_map = copy.deepcopy(lab.signal_map)
        self.lab.qubits = tuple(q.snapshot() for q in lab.qubits)
        if getattr(lab, "transport", None) is not None:
            self.lab.transport = lab.transport.snapshot()
        self.directory = None

    def compile(self, experiment, **options):
        """Compile offline with the configuration captured at connect time."""
        return self.lab.compile(experiment, **options)

    @property
    def session_id(self):
        return self.directory.name if self.directory is not None else None

    def _start_session(self):
        root = "emulation_sessions" if self.lab.emulation else "hardware_sessions"
        self.directory = _reserve(Path.cwd() / "output" / root, "session_%Y%m%d_%H%M%S")

    def _new_run(self):
        # A camera service sees run IDs without the session directory. Keep
        # subsecond precision even for the first run of a new session.
        path = _reserve(self.directory, "run_%Y%m%d_%H%M%S_%f")
        return path, {
            "session_id": self.session_id,
            "session_dir": str(self.directory),
            "run_id": path.name,
            "run_dir": str(path),
        }
