"""Offline TTL lab for the host-call tutorial. Both devices live in memory."""

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from taiyidsl import DeviceSetup, LabConfig
from taiyidsl.runtime import worker_env


def demo_lab():
    db = {
        "core": {"class": "Core", "arguments": {"host": None, "ref_period": 1e-9}},
        "ttl": {"class": "TTLOut", "arguments": {"channel": 1}},
    }
    descriptor = {
        "backend": "artiq",
        "instruments": {"artiq": {"kind": "artiq", "device": "core"}},
        "channels": {"trigger": {"instrument": "artiq", "device": "ttl"}},
        "signals": {"q0.readout": "trigger"},
    }
    setup = DeviceSetup.from_descriptor(descriptor, device_db=db)
    return LabConfig(setup, emulation=False)


def demo_session(lab):
    """Open the public session against a dedicated Python child with fake devices."""
    if lab.backend != "artiq":
        raise ValueError("The offline worker models the ARTIQ TTL demo lab only")
    cmd = [sys.executable, "-u", str(Path(__file__).resolve()), "serve"]
    with patch.object(worker_env, "launch", return_value=(cmd, os.environ.copy())):
        return lab.connect()


def main():
    from taiyidsl.backends.artiq.mock_drivers import _DriverClock, _fake_artiq
    from taiyidsl.runtime import worker_entry
    from taiyidsl.runtime.worker import Worker

    clock = _DriverClock()
    devices = {
        "core": SimpleNamespace(ref_period=1e-9, ref_multiplier=8),
        "ttl": SimpleNamespace(channel=1),
    }

    class DemoWorker(Worker):
        def connect(self):
            return {
                "connected": True,
                "hardware_executed": False,
                "execution_mode": "demo",
            }

        def run(self, directory, callback=None, progress=None, **options):
            receipt = super().run(directory, callback, progress, **options)
            return {**receipt, "hardware_executed": False, "execution_mode": "demo"}

    with _fake_artiq(clock, devices):
        env = sys.modules["artiq.experiment"]
        env.EnvExperiment.__init__ = lambda self, managers: self.build()
        # The export verifier checks RTIO separately. Record submissions only.
        env.kernel = lambda fn: lambda *args: print(fn.__name__, flush=True)
        sys.modules["artiq.language.environment"] = SimpleNamespace(
            ProcessArgumentManager=lambda args: SimpleNamespace(
                check_unprocessed_arguments=lambda: None
            )
        )
        worker_entry.Worker = DemoWorker
        worker_entry.inspect_worker = lambda **kwargs: worker_env.identity()
        worker_entry.main()


if __name__ == "__main__":
    main()
