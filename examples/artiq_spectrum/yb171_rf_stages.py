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
        diagnostic_width_s=100 * us,
    ):
        super().build(gm_offset_v, pump_offset_v, tof_s)
        if not 0 <= camera_rearm_s <= 150 * ms:
            raise ValueError("Vertical absorption readout has 150 ms between frames")
        self.camera_rearm_mu = ceil(camera_rearm_s / self.core.ref_period)
        self.diagnostic_width_s = diagnostic_width_s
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
    def take_image(self):
        """Trigger one diagnostic frame on the vertical camera, without probe light."""
        self.ttl_MindVision_Cam.on()
        delay(self.diagnostic_width_s)
        self.ttl_MindVision_Cam.off()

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


class OpticalAtoms(RFAtoms):
    """Ground-state absorption readout and two-stage 578 nm / optional UV control."""

    def build(self, clock_db, shift_db, rydberg_db=None, **rf):
        super().build(**rf)
        self.setattr_device("AOM_578_Clock")
        self.clock_switch = self.AOM_578_Clock.sw
        self.clock_db = clock_db
        self.shift_db = shift_db
        if rydberg_db is not None:
            self.rydberg_dds = self.get_device("AOM_Rydberg_UV")
            self.rydberg_db = rydberg_db
            # The four MOT cards in the bench device_db are already initialized.
            self.init_uv_cpld = self.rydberg_dds.cpld not in (
                self.AOM_556_Lock.cpld,
                self.AOM_399_Probe.cpld,
                self.AOM_556_pump.cpld,
                self.AOM_556_Probe.cpld,
            )

    @kernel
    def set_clock_carrier(self, frequency_hz, amplitude):
        # The satellite uses a different Urukul protocol from the MOT cards.
        # Its DDS keeps running while the MOT kernels only use its switch TTL.
        self.core.break_realtime()
        self.AOM_578_Clock.sw.off()
        self.AOM_578_Clock.cpld.init()
        self.AOM_578_Clock.cfg_sw(False)
        self.AOM_578_Clock.init()
        # A single-channel attenuation write latches all four cached settings.
        self.AOM_578_Clock.cpld.get_att_mu()
        self.AOM_578_Clock.set_att(self.clock_db)
        self.AOM_578_Clock.set(frequency_hz, amplitude=amplitude)

    @kernel
    def initialize_clock(self):
        self.clock_switch.off()
        self.AOM_578_Shift.sw.off()
        self.initialize_rf()
        # initialize_preparation already initializes the shift DDS and its CPLD.
        self.AOM_578_Shift.cfg_sw(False)

    @kernel
    def initialize_rydberg(self):
        self.rydberg_dds.sw.off()
        self.initialize_clock()
        if self.init_uv_cpld:
            self.rydberg_dds.cpld.init()
        self.rydberg_dds.cfg_sw(False)
        self.rydberg_dds.init()
        self.rydberg_dds.cpld.get_att_mu()
        self.rydberg_dds.set_att(self.rydberg_db)

    @kernel
    def configure_clock(self, shift_hz, shift_amplitude):
        # The lab's MOT restore sets the shift attenuation after every shot.
        self.AOM_578_Shift.cpld.get_att_mu()
        self.AOM_578_Shift.set_att(self.shift_db)
        self.AOM_578_Shift.set(shift_hz, amplitude=shift_amplitude)

    @kernel
    def configure_rydberg(self, frequency_hz, amplitude):
        self.rydberg_dds.set(frequency_hz, amplitude=amplitude)

    @kernel
    def clock_pulse(self, width_s):
        if width_s > 0:
            self.AOM_578_Shift.sw.on()
            self.clock_switch.on()
            delay(width_s)
            self.clock_switch.off()
            self.AOM_578_Shift.sw.off()

    @kernel
    def clock_control(self, width_s, enabled):
        if enabled:
            self.clock_pulse(width_s)
        else:
            delay(width_s)

    @kernel
    def dark_hold(self, time_s):
        delay(time_s)

    @kernel
    def rydberg_pulse(self, width_s):
        if width_s > 0:
            self.rydberg_dds.sw.on()
            delay(width_s)
            self.rydberg_dds.sw.off()

    @kernel
    def read_ground_and_reset(self):
        # Collect all visible ground-state atoms, with no spin-selective blowaway.
        camera_ready_mu = now_mu() + self.camera_rearm_mu
        self.zotino0.set_dac([self.ComField_EW_for_556MOT], [0])
        self.AOM_556_Probe.set(self.probe_hz, amplitude=1.0)
        self.AOM_556_Probe.set_att(self.probe_db)
        delay(self.tof_s)
        at_mu(max(now_mu(), camera_ready_mu))
        self.imaging_556_ver()
        self.initialization()
