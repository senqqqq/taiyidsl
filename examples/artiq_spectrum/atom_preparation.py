"""ARTIQ stages for the 20261120 atom-control preparation and clock-probe lesson.

The original lib._GreenMOTbase comes from the laboratory's artiq-master
checkout. Stage selections and links to the source are in native_mot_clock_zh.
"""

from artiq.experiment import MHz, dB, delay, kernel, ms, us
from lib._GreenMOTbase import _GreenMOTbase


class AtomPreparation(_GreenMOTbase):
    def setattr_device(self, key):
        # The inherited build requests the master's scheduler. None of these
        # stages uses it, and the direct worker has no master scheduler.
        if key != "scheduler":
            super().setattr_device(key)

    def build(self, gm_offset_v, pump_offset_v, tof_s):
        super().build()
        # ARTIQ marks every setattr_argument as invariant. load_mot writes this
        # one before the inherited compression kernel reads it in each shot.
        self.kernel_invariants.discard("T_compress")
        self.gm_offset_v = gm_offset_v
        self.pump_offset_v = pump_offset_v
        self.tof_s = tof_s

    @kernel
    def load_mot(self, compression_s):
        self.T_compress = compression_s
        self.core.break_realtime()
        delay(5 * ms)
        self.prepare_GreenMOT()

    @kernel
    def gray_molasses(self, frequency_hz):
        # GrayMolasses.py, StatePrep.run, lines 60–68.
        self.AOM_556_3DMOT.set(frequency=frequency_hz, amplitude=1.0)
        self.zotino0.set_dac([self.ComField_EW_for_556MOT + self.gm_offset_v], [0])
        delay(0.1 * ms)
        self.AOM_556_3DMOT.sw.on()
        delay(4 * ms)
        self.AOM_556_3DMOT.sw.off()
        self.ttl_556_3DMOT_Sh.off()
        self.zotino0.set_dac([self.ComField_EW_for_556MOT], [0])
        delay(0.1 * ms)

    @kernel
    def optical_pump(self, frequency_hz, attenuation_db):
        # Stateprepartion_Spectrum.py, StatePrepSpectrum._run_sequence, 209–217.
        self.zotino0.set_dac([self.ComField_EW_for_556MOT + self.pump_offset_v], [0])
        delay(1 * ms)
        self.AOM_556_Probe.set(frequency_hz, amplitude=1.0)
        self.AOM_556_Probe.set_att(attenuation_db)
        delay(10 * us)
        self.AOM_556_Probe.sw.on()
        delay(1000 * us)
        self.AOM_556_Probe.sw.off()
        delay(10 * us)

    @kernel
    def read_and_restore(self):
        # Stateprepartion.py, StatePrep._shot, lines 187–193.
        delay(self.tof_s)
        self.zotino0.set_dac([self.ComField_EW_for_556MOT], [0])
        delay(0.1 * ms)
        self.AOM_399_Probe.set(105 * MHz, amplitude=1.0)
        self.AOM_399_Probe.set_att(28.5 * dB)
        self.imaging_399_hor()
        self.initialization()

    @kernel
    def initialize_preparation(self):
        # _GreenMOTbase.init_hardware, with reset owned by the composed root.
        self.core.break_realtime()
        self.AOM_556_Lock.cpld.init()
        self.AOM_556_Lock.init()
        self.AOM_399_Push.cpld.init()
        self.AOM_399_Push.init()
        self.AOM_399_Probe.cpld.init()
        self.AOM_399_Probe.init()
        self.AOM_399_3DMOT.cpld.init()
        self.AOM_399_3DMOT.init()
        self.AOM_399_2DMOT.cpld.init()
        self.AOM_399_2DMOT.init()
        self.AOM_556_Probe.cpld.init()
        self.AOM_556_Probe.init()
        self.AOM_556_3DMOT.cpld.init()
        self.AOM_556_3DMOT.init()
        self.AOM_556_Raman.cpld.init()
        self.AOM_556_Raman.init()
        self.AOM_556_pump.cpld.init()
        self.AOM_556_pump.init()
        self.AOM_578_Shift.cpld.init()
        self.AOM_578_Shift.init()
        self.AOM_399_zeeman.cpld.init()
        self.AOM_399_zeeman.init()
        self.AOM_759_Switch.cpld.init()
        self.AOM_759_Switch.init()
        self.core.break_realtime()
        self.zotino0.init()
        delay(10 * ms)

        # Stateprepartion.py sets the probe switch low and the falling-edge
        # camera trigger high before the first shot.
        self.AOM_556_Probe.cfg_sw(False)
        self.AOM_556_Probe.sw.off()
        self.ttl_Camera_Trig.on()
        delay(10 * us)
