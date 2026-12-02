"""One 171Yb MOT preparation and state-selective absorption readout per RF shot."""

from math import ceil

from artiq.experiment import at_mu, delay, kernel, ms, now_mu, us
from atom_preparation import AtomPreparation


class RFAtoms(AtomPreparation):
    def build(
        self,
        compression_s,
        gm_hz,
        gm_offset_v,
        pump_hz,
        pump_db,
        pump_offset_v,
        blowaway_hz,
        blowaway_db,
        probe_hz,
        probe_db,
        tof_s,
        camera_rearm_s=0.0,
    ):
        super().build(gm_offset_v, pump_offset_v, tof_s)
        if not 0 <= camera_rearm_s <= 150 * ms:
            raise ValueError("Vertical absorption readout has 150 ms between frames")
        self.camera_rearm_mu = ceil(camera_rearm_s / self.core.ref_period)
        self.compression_s = compression_s
        self.gm_hz = gm_hz
        self.pump_hz = pump_hz
        self.pump_db = pump_db
        self.blowaway_hz = blowaway_hz
        self.blowaway_db = blowaway_db
        self.probe_hz = probe_hz
        self.probe_db = probe_db

    @kernel
    def initialize_rf(self):
        self.initialize_preparation()
        self.ttl_MindVision_Cam.off()  # Positive trigger on the vertical camera line.
        delay(10 * us)

    @kernel
    def prepare_atoms(self):
        self.load_mot(self.compression_s)
        self.gray_molasses(self.gm_hz)
        self.optical_pump(self.pump_hz, self.pump_db)

    @kernel
    def read_and_reset(self):
        # The gate-end diagnostic pulse has already fallen. Its camera recovers
        # while the blowaway, bias restore and original time of flight proceed.
        camera_ready_mu = now_mu() + self.camera_rearm_mu
        # Selective removal at the pumping bias (Stateprepartion_Spectrum.py).
        self.AOM_556_Probe.set(self.blowaway_hz, amplitude=1.0)
        self.AOM_556_Probe.set_att(self.blowaway_db)
        delay(10 * us)
        self.AOM_556_Probe.sw.on()
        delay(3 * ms)
        self.AOM_556_Probe.sw.off()
        delay(10 * us)

        self.zotino0.set_dac([self.ComField_EW_for_556MOT], [0])
        self.AOM_556_Probe.set(self.probe_hz, amplitude=1.0)
        self.AOM_556_Probe.set_att(self.probe_db)
        delay(self.tof_s)  # Additional free flight/settling before the first image.
        at_mu(max(now_mu(), camera_ready_mu))
        self.imaging_556_ver()
        self.initialization()
