import datetime
import time
from math import inf

from artiq.coredevice.ad9910 import AD9910, SyncDataEeprom
from artiq.experiment import (
    EnvExperiment,
    MHz,
    NoScan,
    NumberValue,
    RangeScan,
    Scannable,
    TBool,
    TFloat,
    TInt32,
    at_mu,
    dB,
    delay,
    delay_mu,
    kernel,
    kHz,
    ms,
    now_mu,
    us,
)
from numpy import int32, int64


class _Eeprom:
    kernel_invariants = {"source", "core"}

    def __init__(self, source):
        self.source = source
        self.core = source.core
        self.sync_delay_seed = source.sync_delay_seed
        self.io_update_delay = source.io_update_delay

    @kernel
    def init(self):
        self.source.init()
        self.core.break_realtime()
        self.sync_delay_seed = self.source.sync_delay_seed
        self.io_update_delay = self.source.io_update_delay


class _GreenMOTbase(EnvExperiment):
    """
    GreenMOT实验基础类.
    """

    def build(self, with_scan=True):
        self.setattr_device("core")
        self.setattr_device("scheduler")
        self.setattr_device("led2")

        self.setattr_device("AOM_556_Lock")  #  urukul0_ch0
        self.setattr_device("AOM_399_Push")  #  urukul0_ch1
        # self.setattr_device("AOM_")            #  urukul0_ch2
        self.setattr_device("AOM_578_Shift")  #  urukul0_ch3
        self.setattr_device("AOM_399_Probe")  #  urukul1_ch0
        self.setattr_device("AOM_759_Switch")  # urukul1_ch1
        self.setattr_device("AOM_399_3DMOT")  #  urukul1_ch2
        self.setattr_device("AOM_399_2DMOT")  # urukul1_ch3
        self.setattr_device("AOM_556_pump")  #  urukul2_ch0
        self.setattr_device("AOM_399_zeeman")  # urukul2_ch2
        self.AOM_556_Probe_Low = self.get_device("urukul3_ch1")
        self.AOM_556_Probe = self.AOM_556_Probe_Low  # 兼容旧日期的时序
        self.setattr_device("AOM_556_Probe_Low")  # urukul3_ch1
        self.setattr_device("AOM_556_Probe_High")  # urukul0_ch2
        self.setattr_device("AOM_556_3DMOT")  # urukul3_ch2
        self.setattr_device("AOM_556_Raman")  # urukul3_ch3
        self.setattr_device("AOM_578_Clock")  #  urukul6_ch3

        # 主板 DDS 读完 EEPROM 后再恢复 RTIO 余量；卫星钟光沿用子类设置。
        for dds in (
            self.AOM_556_Lock,
            self.AOM_399_Push,
            self.AOM_399_Probe,
            self.AOM_399_3DMOT,
            self.AOM_399_2DMOT,
            self.AOM_556_Probe_Low,
            self.AOM_556_Raman,
            self.AOM_759_Switch,
            self.AOM_556_3DMOT,
            self.AOM_556_pump,
            self.AOM_578_Shift,
            self.AOM_399_zeeman,
        ):
            if isinstance(dds, AD9910) and type(dds.sync_data) is SyncDataEeprom:
                dds.sync_data = _Eeprom(dds.sync_data)

        self.setattr_device("zotino0")
        self.setattr_device("ttl_MindVision_Cam")  # ttl5
        self.setattr_device("ttl_Camera_Trig")  # ttl6
        self.setattr_device("ttl_399_Probe_Sh")  # ttl8
        self.setattr_device("ttl_399_Push_Sh")  # ttl9
        self.setattr_device("ttl_399_3DMOT_Sh")  # ttl10
        self.setattr_device("ttl_556_3DMOT_Sh")  # ttl11
        self.ttl_556_Probe1_Sh = self.get_device(
            "ttl13"
        )  # Probe1 和 Probe1-1 光纤共用快门
        self.ttl_556_Probe2_Sh = self.get_device("ttl19")  # Probe2 光纤
        self.ttl_556_Pump_Sh = self.get_device("ttl16")  # Pump 光纤
        # 兼容旧日期的时序。
        self.ttl_556_Probe_Sh = self.ttl_556_Probe1_Sh
        self.ttl_556_Probe_tilted_Sh = self.ttl_556_Probe1_Sh
        self.ttl_556_Probe_horizontal_Sh = self.ttl_556_Probe2_Sh
        self.ttl_556_Probe_PreBa_Sh = self.ttl_556_Pump_Sh
        self.ttl_Probe1_2_switch = self.get_device("ttl22")
        self.setattr_device(
            "ttl_HBridge_Direction_NEVER_toggle_with_high_current"
        )  # ttl17

        self.setattr_argument(
            "ComField_EW_for_399MOT",
            NumberValue(0.15, unit="V", precision=4),
            group="399 MOT",
        )
        self.setattr_argument(
            "ComField_NS_for_399MOT",
            NumberValue(-2.559, unit="V", precision=4),
            group="399 MOT",
        )
        self.setattr_argument(
            "ComField_UD_for_399MOT",
            NumberValue(-0.95, unit="V", precision=4),
            group="399 MOT",
        )

        self.setattr_argument(
            "f_resonance", NumberValue(102e6, unit="MHz", precision=4), group="556 MOT"
        )
        self.setattr_argument(
            "f_SWAP_start",
            NumberValue(92 * 1e6, unit="MHz", precision=4),
            group="556 MOT",
        )
        self.setattr_argument(
            "f_SWAP_end",
            NumberValue(102 * 1e6, unit="MHz", precision=4),
            group="556 MOT",
        )
        self.setattr_argument(
            "f_SF", NumberValue(101.03 * 1e6, unit="MHz", precision=4), group="556 MOT"
        )
        self.setattr_argument(
            "T_compress",
            NumberValue(
                100 * ms,
                unit="ms",
                min=20 * ms,
                max=1000 * ms,
                step=1 * ms,
                precision=1,
            ),
            group="556 MOT",
        )
        self.setattr_argument(
            "Final_556MOT_Inten",
            NumberValue(-0.03, unit="V", precision=3),
            group="556 MOT",
        )
        self.setattr_argument(
            "ComField_EW_for_556MOT",
            NumberValue(0.375, unit="V", precision=3),
            group="556 MOT",
        )  # OPA547提供东西方向偏置线圈,6V对应1A,最大输出0.5A
        self.setattr_argument(
            "ComField_NS_for_556MOT",
            NumberValue(-2.571, unit="V", precision=4),
            group="556 MOT",
        )
        # CH1/NS（背景补偿 / MOT 对准）：12.05 晚前 +0.135 / +0.147 V，
        # 换源后 +0.219 / +0.2425 V；12.08 再换源后 -2.559 / -2.516 V；
        # 12.19 对准更新为 -2.571 V（硬件叠加 +3 V）。
        self.setattr_argument(
            "ComField_UD_for_556MOT",
            NumberValue(1.030, unit="V", precision=3),
            group="556 MOT",
        )
        if with_scan:
            self.setattr_argument(
                "scan",
                Scannable(
                    default=[
                        NoScan(101.45 * 1e6),
                        RangeScan(101.5 * 1e6, 102 * 1e6, 40),
                    ],
                    unit="MHz",
                ),
                "scan",
            )

    @kernel
    def init_hardware(self, initial_759_on: TBool = True):
        """Cold start for standalone experiments, including the core reset."""
        self.core.reset()
        self.init_devices(initial_759_on)

    @kernel
    def init_devices(self, initial_759_on: TBool):
        """Shared cold start. The caller owns the reset and RTIO slack.

        Keep the original DDS order explicit for static native resource audit.
        """
        self.ttl_556_Pump_Sh.off()
        self.AOM_759_Switch.sw.off()

        self.AOM_556_Lock.cpld.init()
        self.core.break_realtime()
        self.AOM_556_Lock.init()
        self.AOM_399_Push.cpld.init()
        self.core.break_realtime()
        self.AOM_399_Push.init()
        self.AOM_399_Probe.cpld.init()
        self.core.break_realtime()
        self.AOM_399_Probe.init()
        self.AOM_399_3DMOT.cpld.init()
        self.core.break_realtime()
        self.AOM_399_3DMOT.init()
        self.AOM_399_2DMOT.cpld.init()
        self.core.break_realtime()
        self.AOM_399_2DMOT.init()
        self.AOM_556_Probe_Low.cpld.init()
        self.core.break_realtime()
        self.AOM_556_Probe_Low.init()
        self.AOM_556_Raman.cpld.init()
        self.core.break_realtime()
        self.AOM_556_Raman.init()
        self.AOM_759_Switch.cpld.init()
        self.core.break_realtime()
        self.AOM_759_Switch.init()
        self.AOM_556_3DMOT.cpld.init()
        self.core.break_realtime()
        self.AOM_556_3DMOT.init()
        self.AOM_556_pump.cpld.init()
        self.core.break_realtime()
        self.AOM_556_pump.init()
        self.AOM_578_Shift.cpld.init()
        self.core.break_realtime()
        self.AOM_578_Shift.init()
        self.AOM_399_zeeman.cpld.init()
        self.core.break_realtime()
        self.AOM_399_zeeman.init()

        self.core.break_realtime()
        self.zotino0.init()
        delay(10 * ms)
        # 保留原磁场联锁：CH3 先归零，20 ms 后才能切换 H 桥方向。
        self.zotino0.set_dac([-3.0, 0.0, 0.0], [1, 3, 4])
        delay(20 * ms)
        self.ttl_HBridge_Direction_NEVER_toggle_with_high_current.off()
        delay(5 * ms)
        self.AOM_759_Switch.cfg_sw(False)
        self.AOM_759_Switch.cpld.get_att_mu()
        self.core.break_realtime()
        self._configure_759(initial_759_on, setpoint=0.0)

    def prepare(self):
        # self.scan_points = list(self.scan)
        self.scan_points = [float(value) for value in self.scan]

    @kernel
    def start_556_fixed_sweep(self):
        """Start continuous AD9910 DRG sweep without narrowing the range."""
        update_width_mu = self.core.seconds_to_mu(1 * us)
        default_cfr1 = int32(1 << 1)
        default_cfr2 = int32((1 << 5) | (1 << 16) | (1 << 24))
        sweep_cfr1 = int32(default_cfr1 | (1 << 15) | (1 << 14))
        sweep_cfr2 = int32(default_cfr2 | (1 << 19) | (1 << 18) | (1 << 17))
        step_time = 4.0 / self.AOM_556_3DMOT.sysclk
        sweep_period = 1.0 / 240000.0

        lower_ftw = self.AOM_556_3DMOT.frequency_to_ftw(self.f_SWAP_start)
        upper_ftw = self.AOM_556_3DMOT.frequency_to_ftw(self.f_SWAP_end)
        width_ftw = upper_ftw - lower_ftw
        if width_ftw <= 0:
            raise ValueError("f_SWAP_end must be greater than f_SWAP_start")
        up_step = int32(round(width_ftw * step_time / sweep_period))
        if up_step < 1:
            up_step = int32(1)
        amplitude_mu = int32(0x3FFF) << 16

        # Initialize DRG from the current single-tone mode.
        self.AOM_556_3DMOT.cpld.set_profile(2, 7)
        delay(10 * us)
        self.AOM_556_3DMOT.write32(0x00, default_cfr1)
        self.AOM_556_3DMOT.write32(0x01, default_cfr2)
        self.AOM_556_3DMOT.write64(0x15, amplitude_mu, lower_ftw)
        self.AOM_556_3DMOT.cpld.io_update.pulse_mu(update_width_mu)

        self.AOM_556_3DMOT.write64(0x0B, upper_ftw, lower_ftw)
        self.AOM_556_3DMOT.write32(0x0D, (1 << 16) | 1)
        self.AOM_556_3DMOT.write64(0x0C, width_ftw, up_step)
        self.AOM_556_3DMOT.write32(0x00, sweep_cfr1)
        self.AOM_556_3DMOT.write32(0x01, sweep_cfr2)
        self.AOM_556_3DMOT.sw.on()
        self.AOM_556_3DMOT.cpld.io_update.pulse_mu(update_width_mu)
        # Hardware DRG continues sweeping after this function returns.

    @kernel
    def compress_green_MOT_DDS(self):
        """
        Green MOT compression: 80 segments over T_compress (default 100 ms).

        AD9910:
            f_SWAP_start..f_SWAP_end -> single frequency f_SF
            DRG sweep period ~4.167 us (240 kHz)

        Zotino:
            ch0/1/2: ramp from (+0.15, -2.559, -0.95) V to the 556 MOT
                     alignment settings (default +0.375, -2.571, +1.030 V).
            ch3:  0.15 V -> 1.8 V   (MOT magnetic field)
            ch4: -5.5 V -> Final_556MOT_Inten  (556 MOT intensity)
        """

        n_segments = 80
        segment_mu = self.core.seconds_to_mu(self.T_compress / n_segments)
        update_width_mu = self.core.seconds_to_mu(1 * us)

        T_SWAP = 1.0 / 240000.0
        step_time = 4.0 / self.AOM_556_3DMOT.sysclk

        # -----------------------------
        # AD9910 register configuration
        # -----------------------------
        default_cfr1 = int32(1 << 1)

        default_cfr2 = int32((1 << 5) | (1 << 16) | (1 << 24))

        _sweep_cfr1 = int32(default_cfr1 | (1 << 15) | (1 << 14))

        _sweep_cfr2 = int32(default_cfr2 | (1 << 19) | (1 << 18) | (1 << 17))

        # ASF = full scale
        A_mu = int32(0x3FFF) << 16

        # -----------------------------
        # Precalculate DRG parameters
        # -----------------------------
        lower_ftw = [int32(0) for _ in range(80)]
        upper_ftw = [int32(0) for _ in range(80)]
        up_step_ftw = [int32(0) for _ in range(80)]
        down_step_ftw = [int32(0) for _ in range(80)]

        for i in range(n_segments):
            # Keep nonzero sweep width at segment 79
            fraction = i / 80.0

            f_lower = self.f_SWAP_start + (self.f_SF - self.f_SWAP_start) * fraction

            f_upper = self.f_SWAP_end + (self.f_SF - self.f_SWAP_end) * fraction

            lower_ftw[i] = self.AOM_556_3DMOT.frequency_to_ftw(f_lower)

            upper_ftw[i] = self.AOM_556_3DMOT.frequency_to_ftw(f_upper)

            width_ftw = upper_ftw[i] - lower_ftw[i]

            step_ftw = int32(round(width_ftw * step_time / T_SWAP))

            if step_ftw < 1:
                step_ftw = int32(1)

            up_step_ftw[i] = step_ftw
            down_step_ftw[i] = width_ftw

        f_SF_ftw = self.AOM_556_3DMOT.frequency_to_ftw(self.f_SF)

        # DRG is already running from start_556_fixed_sweep().
        # Do not disable/reinitialize it here: only update the limits.
        self.core.break_realtime()
        delay(10 * ms)

        # -----------------------------
        # Decrease 556 MOT power and increase the CH3 gradient over T_compress.
        # -----------------------------
        t0 = now_mu()

        v0_start = 0.15
        v1_start = -2.559
        v2_start = -0.95
        self.zotino0.set_dac(
            [v0_start, v1_start, v2_start, 0.15, -5.5], [0, 1, 2, 3, 4]
        )

        # Activate first DDS sweep
        self.AOM_556_3DMOT.cpld.io_update.pulse_mu(update_width_mu)

        # -----------------------------
        # 79 subsequent updates
        # -----------------------------
        for i in range(1, n_segments):
            # Calculate Zotino voltages
            fraction = i / 80.0
            v0 = v0_start + (self.ComField_EW_for_556MOT - v0_start) * fraction
            v1 = v1_start + (self.ComField_NS_for_556MOT - v1_start) * fraction
            v2 = v2_start + (self.ComField_UD_for_556MOT - v2_start) * fraction
            v3 = 0.15 + (1.8 - 0.15) * fraction
            v4 = -5.5 + (self.Final_556MOT_Inten + 5.5) * fraction

            # Prepare DDS parameters for this segment
            self.AOM_556_3DMOT.write64(0x0B, upper_ftw[i], lower_ftw[i])

            self.AOM_556_3DMOT.write64(0x0C, down_step_ftw[i], up_step_ftw[i])

            # Schedule step i of the adjustable compression duration
            deadline = t0 + i * segment_mu

            if now_mu() >= deadline:
                raise ValueError("DDS/Zotino compression timing overrun")

            at_mu(deadline)

            # Latch the three bias axes, gradient and intensity together.
            self.zotino0.set_dac([v0, v1, v2, v3, v4], [0, 1, 2, 3, 4])

            # Apply new DDS sweep range
            self.AOM_556_3DMOT.cpld.io_update.pulse_mu(update_width_mu)

        # -----------------------------
        # Prepare final single frequency
        # -----------------------------
        self.AOM_556_3DMOT.write64(0x15, A_mu, f_SF_ftw)

        # Disable DRG
        self.AOM_556_3DMOT.write32(0x00, default_cfr1)

        self.AOM_556_3DMOT.write32(0x01, default_cfr2)

        # -----------------------------
        # Final update at self.T_compress
        # -----------------------------
        deadline = t0 + n_segments * segment_mu

        if now_mu() >= deadline:
            raise ValueError("Final DDS switch timing overrun")

        at_mu(deadline)

        # Final Zotino values
        self.zotino0.set_dac(
            [
                self.ComField_EW_for_556MOT,
                self.ComField_NS_for_556MOT,
                self.ComField_UD_for_556MOT,
                1.8,
                self.Final_556MOT_Inten,
            ],
            [0, 1, 2, 3, 4],
        )

        # Apply final DDS single-frequency configuration
        self.AOM_556_3DMOT.cpld.io_update.pulse_mu(update_width_mu)

    @kernel
    def _configure_759(self, enabled: TBool, setpoint: TFloat = 8.3):
        self.AOM_759_Switch.set(100 * MHz)
        self.AOM_759_Switch.set_att(6 * dB)
        self.zotino0.set_dac([setpoint], [6])
        self.AOM_759_Switch.sw.set_o(enabled)
        delay(
            0.1 * ms
        )  # Leave the DAC bus clear for the caller as well as for loading.

    @kernel
    def start_lasers(self, initial_759_on: TBool = True, setpoint_759: TFloat = inf):
        if not initial_759_on:
            self.AOM_759_Switch.sw.off()  # Do not inherit ON from the previous shot.

        self.zotino0.set_dac(
            [
                self.ComField_EW_for_399MOT,
                self.ComField_NS_for_399MOT,
                self.ComField_UD_for_399MOT,
                0.0,
                5.5,
            ],
            [0, 1, 2, 3, 4],
        )
        delay(0.1 * ms)
        self.AOM_399_zeeman.set(108 * MHz)
        self.AOM_399_zeeman.set_att(21.5 * dB)
        self.AOM_399_zeeman.sw.on()
        delay(0.1 * ms)

        self.ttl_556_3DMOT_Sh.on()
        self.AOM_556_3DMOT.set(self.f_resonance)
        self.AOM_556_3DMOT.set_att(19.5 * dB)
        self.AOM_556_3DMOT.sw.on()
        delay(0.1 * ms)

        self.ttl_399_Push_Sh.on()
        self.AOM_399_Push.set(110 * MHz)
        self.AOM_399_Push.set_att(28.5 * dB)
        self.AOM_399_Push.sw.on()
        delay(0.1 * ms)

        self.ttl_399_Probe_Sh.off()
        self.AOM_399_Probe.set(105 * MHz)
        self.AOM_399_Probe.set_att(28.5 * dB)
        self.AOM_399_Probe.sw.off()
        delay(0.1 * ms)

        self.ttl_556_Probe1_Sh.off()
        self.AOM_556_Probe_Low.set(101.3 * MHz, amplitude=1.0)
        self.AOM_556_Probe_High.set(101.3 * MHz, amplitude=1.0)
        self.AOM_556_Probe_High.set_att(20.5 * dB)  # 27.5
        self.AOM_556_Probe_Low.set_att(20.5 * dB)  # 27.5
        self.AOM_556_Probe_Low.sw.off()
        self.AOM_556_Probe_High.sw.off()
        delay(0.1 * ms)

        self.AOM_399_2DMOT.set(182 * MHz)
        self.AOM_399_2DMOT.set_att(15.5 * dB)
        self.AOM_399_2DMOT.sw.on()
        delay(0.1 * ms)

        self.ttl_399_3DMOT_Sh.on()
        self.AOM_399_3DMOT.set(182 * MHz)
        self.AOM_399_3DMOT.set_att(15.5 * dB)
        self.AOM_399_3DMOT.sw.on()
        delay(0.1 * ms)

        if setpoint_759 == inf:  # Omitted: use the default in _configure_759.
            self._configure_759(initial_759_on)
        else:
            self._configure_759(initial_759_on, setpoint_759)

        # 开始装载场 ramp 前等 10 ms。
        delay(10 * ms)

    @kernel
    def start_B_field(self):
        for i in range(500):
            self.zotino0.set_dac(
                [0.001 + 3.5 / 500 * i, (0.001 + 5.5 / 500 * i) * (-1)], [3, 4]
            )
            delay(100 / 500 * ms)
        delay(1000 * ms)

    @kernel
    def alternate_probe_fibers(self, imaging_time: TFloat, frequency: TFloat = 5 * kHz):
        """曝光时切换 TTL22，频率为完整周期频率，占空比 50%，结束留低。"""
        if not (0.0 < frequency <= 0.5 / self.core.coarse_ref_period):
            raise ValueError(
                "Probe switch frequency must be positive "
                "and allow at least one RTIO coarse tick per half-period"
            )
        half_mu = int64(
            round(min(0.5 / frequency, imaging_time) / self.core.ref_period)
        )
        remaining_mu = int64(round(imaging_time / self.core.ref_period))
        while remaining_mu > 0:
            high_mu = min(half_mu, remaining_mu)
            low_mu = min(half_mu, remaining_mu - high_mu)
            self.ttl_Probe1_2_switch.pulse_mu(high_mu)
            delay_mu(low_mu)
            remaining_mu -= high_mu + low_mu

    @kernel
    def imaging_399_hor(self):
        self.ttl_Camera_Trig.off()  # Falling edge triggers the small camera.
        delay(0.15 * ms)
        self.AOM_399_Probe.sw.on()
        delay(0.01 * ms)
        self.AOM_399_Probe.sw.off()
        self.ttl_Camera_Trig.on()

        delay(50 * ms)

        self.ttl_Camera_Trig.off()
        delay(0.15 * ms)
        self.AOM_399_Probe.sw.on()
        delay(0.01 * ms)
        self.AOM_399_Probe.sw.off()
        self.ttl_Camera_Trig.on()

        self.ttl_399_Probe_Sh.off()
        delay(50 * ms)

        self.ttl_Camera_Trig.off()
        delay(0.15 * ms)
        self.AOM_399_Probe.sw.off()
        delay(0.01 * ms)
        self.AOM_399_Probe.sw.off()
        self.ttl_Camera_Trig.on()

    @kernel
    def imaging_556_ver(self):
        self.ttl_MindVision_Cam.on()
        delay(0.05 * ms)
        self.AOM_556_Probe_Low.sw.on()
        delay(0.05 * ms)
        self.AOM_556_Probe_Low.sw.off()
        self.ttl_MindVision_Cam.off()
        delay(150 * ms)

        self.ttl_MindVision_Cam.on()
        delay(0.05 * ms)
        self.AOM_556_Probe_Low.sw.on()
        delay(0.05 * ms)
        self.AOM_556_Probe_Low.sw.off()
        self.ttl_MindVision_Cam.off()
        self.ttl_556_Probe1_Sh.off()
        delay(150 * ms)

        self.ttl_MindVision_Cam.on()
        delay(0.05 * ms)
        self.AOM_556_Probe_Low.sw.off()
        delay(0.05 * ms)
        self.AOM_556_Probe_Low.sw.off()
        self.ttl_MindVision_Cam.off()
        delay(150 * ms)

    @kernel
    def imaging_556_fluo(self):
        self.ttl_MindVision_Cam.on()
        delay(0.05 * ms)
        self.AOM_556_Probe_Low.sw.on()
        delay(1000 * ms)
        self.AOM_556_Probe_Low.sw.off()
        self.ttl_MindVision_Cam.off()

        delay(1100 * ms)

        self.ttl_MindVision_Cam.on()
        delay(0.05 * ms)
        self.AOM_556_Probe_Low.sw.on()
        delay(1000 * ms)
        self.AOM_556_Probe_Low.sw.off()
        self.ttl_MindVision_Cam.off()

    @kernel
    def prepare_GreenMOT(
        self,
        initial_759_on: TBool = True,
        final_759_on: TBool = True,
        final_556_shutter_open: TBool = True,
        preopen_399_probe: TBool = False,
        preopen_556_probe: TBool = False,
        setpoint_759: TFloat = inf,
        release_ns: TFloat = -2.559,
    ):
        """Prepare MOT; optionally open the probe shutters during the final hold."""
        # 399 MOT 装载时先补偿背景场；556 MOT 压缩从同一组电压起步。
        self.zotino0.set_dac([0.15, -2.559, -0.95], [0, 1, 2])
        delay(0.1 * ms)
        self.start_lasers(initial_759_on, setpoint_759)
        self.start_B_field()

        self.AOM_399_Push.sw.off()
        self.ttl_399_Push_Sh.off()
        self.AOM_399_2DMOT.sw.off()
        self.AOM_399_zeeman.sw.off()

        self.core.break_realtime()
        delay(10 * ms)
        self.start_556_fixed_sweep()
        delay(5 * ms)
        self.ttl_399_3DMOT_Sh.off()
        self.AOM_399_3DMOT.sw.off()

        # ---------------decrease -----------
        for i in range(100):
            # self.AOM_399_3DMOT.set_att((15.5 + (30.5 - 15.5) / 100 * i) * dB)
            self.zotino0.set_dac([3.5 + (0.15 - 3.5) / 100 * i], [3])
            delay((30 / 100) * ms)
        delay(5 * ms)

        # ---------------compress MOT-----------
        self.core.break_realtime()
        self.compress_green_MOT_DDS()

        # # test for 556 probe-2 beam alignment ---(temp) setup test
        # # START TEST
        # # # blabla...
        # self.ttl_556_Pump_Sh.on()
        # delay(20 * ms)
        # self.core.break_realtime()
        # self.compress_green_MOT_DDS()
        # self.AOM_556_Probe_Low.set_att(31.5 * dB)
        # self.AOM_556_Probe_Low.set(101.5 * MHz, amplitude=0.75)
        # self.AOM_556_Probe_Low.sw.on()
        # delay(15 * ms)
        # # END TEST

        if preopen_399_probe:
            self.ttl_399_Probe_Sh.on()
        if preopen_556_probe:
            self.ttl_556_Probe1_Sh.on()
        delay(15 * ms)  # Hold CH3 at 1.8 V with the 556 MOT light on.

        self.ttl_556_3DMOT_Sh.set_o(final_556_shutter_open)
        self.AOM_759_Switch.sw.set_o(final_759_on)
        self._finish_green_mot(release_ns)

    def get_time(self) -> TFloat:
        return time.time()

    def format_completion_time(self, timestamp) -> TInt32:
        completion_time = datetime.datetime.fromtimestamp(timestamp)
        encoded_time = (
            completion_time.hour * 10000
            + completion_time.minute * 100
            + completion_time.second
        )
        return int(encoded_time)

    @kernel
    def _finish_green_mot(self, release_ns: TFloat = -2.559):
        # End of preparation: cut the 556 RF before dropping the coil current.
        self.AOM_556_3DMOT.sw.off()
        # 关光 50 µs 后，CH0–2 同时切换；同一次 DAC 更新让 CH3 归零。
        delay(50 * us)
        self.zotino0.set_dac([0.15, release_ns, -0.95, 0.0], [0, 1, 2, 3])

    @kernel
    def initialization(self):
        delay(100 * ms)
        self.ttl_399_Probe_Sh.off()
        # self.zotino0.set_dac([0.15, -2.559, -0.95, 0.0, 5.5], [0, 1, 2, 3, 4])
        # OPA547提供东西方向偏置线圈,6V对应1A,最大输出0.5A
        self.zotino0.set_dac(
            [0.0, -3.0, 0.0, 0.0, 0.0], [0, 1, 2, 3, 4]
        )  # OPA547提供东西方向偏置线圈,6V对应1A,最大输出0.5A

        delay(0.15 * ms)
        self.AOM_399_2DMOT.sw.off()
        self.AOM_556_3DMOT.sw.off()
        self.ttl_556_3DMOT_Sh.off()
        self.ttl_MindVision_Cam.off()
        self.ttl_556_Probe1_Sh.off()
        self.AOM_759_Switch.sw.off()
        self.zotino0.set_dac([-0.01], [6])
        delay(0.1 * ms)
        self.core.wait_until_mu(now_mu())
        delay(200 * ms)

    @kernel
    def ramp_759(self, duration: TFloat, start_v: TFloat, end_v: TFloat):
        """CH6 等比变功率。起点须已设好；两端相等时仍等时写入。"""
        if start_v <= 0.0 or end_v <= 0.0 or duration <= 0.0:
            raise ValueError("759 ramp requires positive duration and setpoints")
        steps = 100
        ratio = (end_v / start_v) ** (1.0 / steps)
        voltage = start_v
        for _ in range(steps - 1):
            delay(duration / steps)
            voltage *= ratio
            self.zotino0.set_dac([voltage], [6])
        delay(duration / steps)
        self.zotino0.set_dac([end_v], [6])  # 末点精确落在目标电压

    @kernel
    def Gray_Molasses_Cooling(self, frequency: TFloat = 107.506 * MHz):
        self.AOM_556_3DMOT.set_att(30.5 * dB)
        self.AOM_556_3DMOT.set(frequency, amplitude=1.0)
        self.ttl_556_3DMOT_Sh.on()
        delay(20 * ms)
        self.AOM_556_3DMOT.sw.on()
        self.zotino0.set_dac([-0.15], [4])
        delay(5 * ms)
        self.AOM_556_3DMOT.sw.off()
        self.zotino0.set_dac([+0.5], [4])
        self.ttl_556_3DMOT_Sh.off()
        delay(20 * ms)
