"""Fixed-tweezer preparation and 556 nm site fluorescence for a global gate.

The lab's lib._GreenMOTbase supplies the MOT and the 759 nm trap loading.
The LAC and fluorescence working points follow the 20261120
tweezer_556_fluorescence.py example. Each fluorescence call produces one
positive exposure pulse on the vertical camera line.
"""

from fractions import Fraction

from artiq.experiment import MHz, at_mu, dB, delay, delay_mu, kernel, ms, now_mu, us
from atom_preparation import AtomPreparation
from numpy import int64


def _ticks(seconds, ref_period):
    """Match the DSL's exact decimal timing contract in the host build."""
    ticks = Fraction(str(seconds)) / Fraction(str(ref_period))
    if ticks.denominator != 1:
        raise ValueError(f"{seconds} s is off the ARTIQ core grid {ref_period} s")
    return int64(ticks.numerator)


class SingleQubitAtoms(AtomPreparation):
    def build(
        self,
        exposure_s,
        rearm_s,
        image_setup_s,
        light_lead_s,
        blowaway_s,
        blowaway_tail_s,
        compression_s=0.100,
        lac_hz=102.2e6,
        lac_v=-0.05,
        fluorescence_hz=102.05e6,
        fluorescence_v=-0.1,
        fluorescence_db=31.5,
        gm_hz=105.4e6,
        gm_offset_v=2.475,
        pump_hz=106.1e6,
        pump_db=27.5,
        pump_offset_v=2.4,
        blowaway_hz=114.5e6,
        blowaway_db=27.5,
    ):
        super().build(gm_offset_v, pump_offset_v, tof_s=0.0)
        self.setattr_device("ttl_556_3D_3_Sh")
        self.exposure_mu = _ticks(exposure_s, self.core.ref_period)
        self.rearm_mu = _ticks(rearm_s, self.core.ref_period)
        self.image_setup_mu = _ticks(image_setup_s, self.core.ref_period)
        self.light_lead_mu = _ticks(light_lead_s, self.core.ref_period)
        self.blowaway_mu = _ticks(blowaway_s, self.core.ref_period)
        self.blowaway_tail_mu = _ticks(blowaway_tail_s, self.core.ref_period)
        self.compression_s = compression_s
        self.lac_hz = lac_hz
        self.lac_v = lac_v
        self.fluorescence_hz = fluorescence_hz
        self.fluorescence_v = fluorescence_v
        self.fluorescence_db = fluorescence_db
        self.gm_hz = gm_hz
        self.pump_hz = pump_hz
        self.pump_db = pump_db
        self.blowaway_hz = blowaway_hz
        self.blowaway_db = blowaway_db

    @kernel
    def initialize_atoms(self):
        # One initialization/readback per MOT Urukul. A single-channel
        # attenuation write latches all four channels on that card.
        self.core.break_realtime()
        self.ttl_MindVision_Cam.off()
        self.AOM_399_Push.cpld.init()
        self.AOM_399_Probe.cpld.init()
        self.AOM_399_zeeman.cpld.init()
        self.AOM_556_3DMOT.cpld.init()
        self.AOM_399_Push.cpld.get_att_mu()
        self.AOM_399_Probe.cpld.get_att_mu()
        self.AOM_399_zeeman.cpld.get_att_mu()
        self.AOM_556_3DMOT.cpld.get_att_mu()
        self.AOM_399_Push.init()
        self.AOM_399_Probe.init()
        self.AOM_399_3DMOT.init()
        self.AOM_399_2DMOT.init()
        self.AOM_399_zeeman.init()
        self.AOM_759_Switch.init()
        self.AOM_556_Probe.init()
        self.AOM_556_3DMOT.init()
        self.AOM_556_Probe.cfg_sw(False)
        self.AOM_556_Probe.sw.off()
        self.AOM_556_3DMOT.cfg_sw(False)
        self.AOM_556_3DMOT.sw.off()
        self.core.break_realtime()
        self.zotino0.init()
        delay(10 * ms)

    @kernel
    def load(self):
        # prepare_GreenMOT enables the stationary 759 nm trap through its
        # switch and Zotino ch6. It remains on until the end of this shot.
        self.ttl_556_3D_3_Sh.on()
        self.load_mot(self.compression_s)
        self.ttl_556_3D_3_Sh.off()
        # Only the main 556 beam path is used for LAC and imaging.
        self.AOM_556_3DMOT.set(self.lac_hz, amplitude=1.0)
        self.AOM_556_3DMOT.set_att(self.fluorescence_db)
        self.zotino0.set_dac([0.5], [4])
        delay(30 * ms)
        self.zotino0.set_dac([self.lac_v], [4])
        self.AOM_556_3DMOT.sw.on()
        delay(20 * ms)  # Light-assisted collisions in the loaded tweezers.
        self.AOM_556_3DMOT.sw.off()

    @kernel
    def fluorescence(self):
        # Re-establish the same optical path, intensity and bias for both
        # images. The DDS switch gates light inside the camera exposure.
        opened_mu = now_mu() + self.image_setup_mu
        self.ttl_556_3DMOT_Sh.on()
        delay(100 * us)  # Leave room for Zotino's back-scheduled SPI writes.
        self.zotino0.set_dac([self.ComField_EW_for_556MOT, self.fluorescence_v], [0, 4])
        self.AOM_556_3DMOT.set(self.fluorescence_hz, amplitude=1.0)
        self.AOM_556_3DMOT.set_att(self.fluorescence_db)
        if now_mu() + self.core.seconds_to_mu(20 * ms) > opened_mu:
            raise ValueError("Insufficient fluorescence shutter and bias settling time")
        at_mu(opened_mu)
        self.ttl_MindVision_Cam.on()
        delay_mu(self.light_lead_mu)
        self.AOM_556_3DMOT.sw.on()
        delay_mu(self.exposure_mu - self.light_lead_mu)
        self.AOM_556_3DMOT.sw.off()
        self.ttl_MindVision_Cam.off()
        delay_mu(self.rearm_mu)

    @kernel
    def prepare(self):
        # The first image scatters photons. Restore the MOT attenuation and
        # intensity for the four-ms molasses, then prepare the spin anew.
        self.AOM_556_3DMOT.set_att(19.5 * dB)
        self.zotino0.set_dac([self.Final_556MOT_Inten], [4])
        self.gray_molasses(self.gm_hz)
        self.optical_pump(self.pump_hz, self.pump_db)
        # Arm the state-selective beam with its switch low. A clock shot
        # never opens it. The RF suffix only needs a timed switch pulse.
        self.AOM_556_Probe.set(self.blowaway_hz, amplitude=1.0)
        self.AOM_556_Probe.set_att(self.blowaway_db)
        delay(10 * us)

    @kernel
    def blowaway(self):
        self.AOM_556_Probe.sw.on()
        delay_mu(self.blowaway_mu)
        self.AOM_556_Probe.sw.off()
        delay_mu(self.blowaway_tail_mu)

    @kernel
    def restore(self):
        self.ttl_399_Probe_Sh.off()
        self.ttl_556_Probe_Sh.off()
        self.ttl_556_3DMOT_Sh.off()
        self.AOM_556_3DMOT.sw.off()
        self.AOM_556_Probe.sw.off()
        self.AOM_759_Switch.sw.off()
        delay(100 * us)
        self.zotino0.set_dac([0.15, 0.135, -0.95, 0.0, 0.01, 0.0], [0, 1, 2, 3, 4, 6])
        self.AOM_399_zeeman.set(108 * MHz)
        self.AOM_399_zeeman.sw.off()
        delay(200 * ms)
