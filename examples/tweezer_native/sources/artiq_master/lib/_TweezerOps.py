"""光镊公共时序，取自 20261221 的 spectroscopy_RF_single_qubits_Probe2_EOM.py。

RF 实验入口先 core.reset()、拉低 TTL14，调用 initialize_tweezer() 后再次拉低 TTL14。
EOM、Rigol 和扫描仍由实验管理。以下是一发的调用顺序（电压单位 V）：

    bias_v, pre_v, ba_v = 7.23, 2.0, 0.208
    imaging_v, blue_v = 3.9, 1.3
    self.core.break_realtime()
    delay(5 * ms)
    self.prepare_GreenMOT(
        initial_759_on=True, final_759_on=True, final_556_shutter_open=True,
        setpoint_759=imaging_v,
    )
    self.load_tweezers(bias_v)

    # 蓝 LAC 前等比降阱，红 LAC 前回升到成像阱深。
    self.lac(
        trap_v=imaging_v, blue_trap_v=blue_v,
        blue_frequency=108.432e6, blue_duration=200e-3, blue_intensity_v=-0.75,
        blue_amplitude=0.9, blue_attenuation=31.5,
        red_frequency=95.43e6, red_intensity_v=-0.05,
    )
    self.Gray_Molasses_Cooling()
    self.imaging(clear_first=True)
    delay(100 * ms)  # 首拍结束到再冷却
    self.Gray_Molasses_Cooling()

    self.ramp_tweezer(50 * ms, imaging_v, pre_v)
    delay(10 * ms)
    self.state_prep()
    delay(20 * ms)  # 态制备结束到 RF 门
    # 在这里插入 RF 门，或等长的暗等待。
    self.ramp_tweezer(50 * ms, pre_v, ba_v)
    delay(10 * ms)
    self.blowaway()
    self.ramp_tweezer(50 * ms, ba_v, imaging_v)
    delay(10 * ms)

    self.imaging()
    self.restore(bias_v)
    # 原实验在此发布进度，再执行基类的第二次归位。
    self.initialization()

参数用 Hz、s、V、dB；DDS amplitude 为 0–1。Probe 和 Pump 操作发出关快门指令后
不等机械闭合，后续间隔由实验安排。LAC 与 GMC 的快门等待仍在各自函数内。
"""

from artiq.coredevice.ad9910 import AD9910, SyncDataEeprom
from artiq.experiment import (
    MHz,
    TBool,
    TFloat,
    at_mu,
    dB,
    delay,
    kernel,
    ms,
    now_mu,
    parallel,
    portable,
    us,
)
from numpy import int64

from lib._GreenMOTbase import _Eeprom, _GreenMOTbase


class _TweezerOps(_GreenMOTbase):
    """由具体实验继承。只管理光镊和原子操作，不接管 RF 门、Rigol 或 EOM。"""

    def build(self):
        super().build(with_scan=False)
        # 参照基类的 Probe Low，High 也需要在读完 EEPROM 后恢复 RTIO 余量。
        high = self.AOM_556_Probe_High
        if isinstance(high, AD9910) and isinstance(high.sync_data, SyncDataEeprom):
            high.sync_data = _Eeprom(high.sync_data)

    def prepare(self):
        """不执行基类对 self.scan 的展开。需要扫描时由具体实验覆盖。"""

    @kernel
    def initialize_tweezer(self):
        """独立 ARTIQ 入口。DSL 从已 reset 的根内核直接调用 init_devices。"""
        self.close_probe_and_pump()
        self.core.wait_until_mu(now_mu())  # 关光事件执行后才能 reset，不等机械闭合。
        self.init_hardware(initial_759_on=True)
        self.init_probe_channels()

    @kernel
    def init_probe_channels(self):
        self.core.break_realtime()
        self.AOM_556_Probe_High.cfg_sw(False)
        self.AOM_556_Probe_High.init()
        self.core.break_realtime()
        self.AOM_556_Probe_Low.cfg_sw(False)

        # 写单通道衰减时会锁存整板设置，先读回三块板的当前值。
        self.AOM_556_Probe_High.cpld.get_att_mu()
        self.core.break_realtime()
        self.AOM_556_Probe_Low.cpld.get_att_mu()
        self.core.break_realtime()
        self.AOM_399_zeeman.cpld.get_att_mu()
        self.core.break_realtime()

    @kernel
    def close_probe_and_pump(self):
        """仅发出关光指令。调用方在 reset 或退出前负责同步 RTIO。"""
        self.AOM_556_Probe_Low.sw.off()
        self.AOM_556_Probe_High.sw.off()
        self.ttl_556_Pump_Sh.off()
        self.ttl_556_Probe1_Sh.off()  # 不使用 Probe1，始终保持快门关闭。
        self.ttl_556_Probe2_Sh.off()
        self.ttl_Probe1_2_switch.off()

    # ---------- 装载、磁场与阱深 ----------

    @kernel
    def ramp_bias_field(self, bias_v: TFloat, up: TBool, duration: TFloat = 20e-3):
        """CH1 在 MOT 释放时的背景补偿和实验偏置之间往返，沿用同一组 50 步。"""
        if duration <= 0.0:
            raise ValueError("Bias ramp duration must be positive")
        background_v = -2.559
        for i in range(1, 51):
            delay(duration / 50)
            step = i if up else 50 - i
            voltage = background_v + (bias_v - background_v) * step / 50
            self.zotino0.set_dac([voltage], [1])

    @kernel
    def load_tweezers(self, bias_v: TFloat):
        """MOT 释放后设置 556 光强、等待装载并升偏置场。759 已由外层设好。"""
        delay(0.1 * ms)
        self.zotino0.set_dac([0.5], [4])
        delay(100 * ms)
        self.ramp_bias_field(bias_v, up=True)
        delay(5 * ms)

    @kernel
    def ramp_tweezer(self, duration: TFloat, start_v: TFloat, end_v: TFloat):
        """CH6 从已设好的起点等比走 100 步。稳定等待由调用者安排。"""
        if not (duration > 0.0 and start_v > 0.0 and end_v > 0.0):
            raise ValueError("759 ramp requires positive duration and setpoints")
        steps = 100
        step_time = duration / steps
        ratio = (end_v / start_v) ** (1.0 / steps)
        voltage = start_v
        # 起点不重写；恒阱对照也保持相同的写入次数和间隔。
        for _ in range(steps - 1):
            delay(step_time)
            voltage *= ratio
            self.zotino0.set_dac([voltage], [6])
        delay(step_time)
        self.zotino0.set_dac([end_v], [6])  # 最后一步直接写目标值，避免累乘误差。

    @portable
    def _check_556_dds(self, frequency: TFloat, amplitude: TFloat, attenuation: TFloat):
        if not (1 * MHz <= frequency <= 400 * MHz):
            raise ValueError("556 DDS frequency must be in 1–400 MHz")
        if not (0.0 <= amplitude <= 1.0):
            raise ValueError("556 DDS amplitude must be in 0–1")
        if not (0.0 <= attenuation <= 31.5 * dB):
            raise ValueError("556 DDS attenuation must be in 0–31.5 dB")

    @kernel
    def lac(
        self,
        trap_v: TFloat = 3.9,
        blue_trap_v: TFloat = 1.3,
        blue_frequency: TFloat = 108.432e6,
        blue_duration: TFloat = 200e-3,
        blue_intensity_v: TFloat = -0.75,
        red_frequency: TFloat = 95.43e6,
        red_duration: TFloat = 100e-3,
        red_intensity_v: TFloat = -0.05,
        blue_amplitude: TFloat = 0.9,
        blue_attenuation: TFloat = 31.5,
    ):
        """降阱 → 蓝失谐 LAC → 回阱 → 红失谐 LAC。光强控制用 CH4，阱深用 CH6。"""
        self._check_556_dds(blue_frequency, blue_amplitude, blue_attenuation)
        if trap_v <= 0.0 or blue_trap_v <= 0.0:
            raise ValueError("LAC requires positive tweezer setpoints")
        if blue_duration <= 0.0 or red_duration <= 0.0:
            raise ValueError("LAC durations must be positive")

        mot = self.AOM_556_3DMOT
        # LAC 比两拍间的 ramp 多写一次起点，末点也占 1 ms，随后稳定 10 ms。
        self.zotino0.set_dac([trap_v], [6])
        self.ramp_tweezer(100 * ms, trap_v, blue_trap_v)
        delay(1 * ms)
        delay(10 * ms)

        mot.set_att(blue_attenuation)
        mot.set(blue_frequency, amplitude=blue_amplitude)
        self.zotino0.set_dac([blue_intensity_v], [4])
        mot.sw.on()
        delay(blue_duration)
        mot.sw.off()
        mot.set(red_frequency, amplitude=0.0)

        self.zotino0.set_dac([blue_trap_v], [6])
        self.ramp_tweezer(100 * ms, blue_trap_v, trap_v)
        delay(1 * ms)
        delay(10 * ms)

        mot.set_att(30.5 * dB)
        mot.set(red_frequency, amplitude=0.35)
        delay(0.1 * ms)
        mot.sw.on()
        self.zotino0.set_dac([red_intensity_v], [4])
        delay(red_duration)
        mot.sw.off()
        mot.set(red_frequency, amplitude=0.0)
        self.zotino0.set_dac([0.5], [4])
        self.ttl_556_3DMOT_Sh.off()
        delay(20 * ms)

    # ---------- 成像、态制备与吹除共用 Probe Low ----------

    @kernel
    def imaging(
        self,
        duration: TFloat = 50e-3,
        low_frequency: TFloat = 95.471285e6,
        high_frequency: TFloat = 106.841482e6,
        amplitude: TFloat = 0.6,
        low_att: TFloat = 31.5,
        high_att: TFloat = 31.5,
        clear_first: TBool = False,
    ):
        """Probe2 双音成像。duration 是照明时间，不是相机 TTL 宽度。"""
        self._check_556_dds(low_frequency, amplitude, low_att)
        self._check_556_dds(high_frequency, amplitude, high_att)
        light_mu = int64(round(duration / self.core.ref_period))
        if light_mu <= 0:
            raise ValueError("Imaging duration must be positive")

        self.ttl_Probe1_2_switch.off()  # TTL22 低：Probe2
        self.ttl_556_Probe2_Sh.on()
        delay(20 * ms)
        if clear_first:
            self.ttl_MindVision_Cam.pulse(1 * ms)
            delay(100 * ms)

        # 先触发相机，再重写两音；上一段 Pump 可能改过 Low 的频率和衰减。
        self.ttl_MindVision_Cam.on()
        delay(1 * ms)
        low = self.AOM_556_Probe_Low
        high = self.AOM_556_Probe_High
        with parallel:
            low.set_att(low_att)
            high.set_att(high_att)
        low.set(low_frequency, amplitude=amplitude)
        high.set(high_frequency, amplitude=amplitude)

        # 两音在同一个粗时钟边沿打开，照明宽度从这里开始计。
        tick = int64(self.core.ref_multiplier)
        start = (now_mu() + tick - 1) // tick * tick
        at_mu(start)
        with parallel:
            low.sw.on()
            high.sw.on()
        at_mu(start + light_mu)
        with parallel:
            low.sw.off()
            high.sw.off()
        delay(1 * us)
        with parallel:
            low.set(low_frequency, amplitude=0.0)
            high.set(high_frequency, amplitude=0.0)
        self.ttl_MindVision_Cam.off()
        self.ttl_556_Probe2_Sh.off()

    @kernel
    def state_prep(
        self,
        frequency: TFloat = 107.114900e6,
        duration: TFloat = 15e-6,
        amplitude: TFloat = 0.50,
        attenuation: TFloat = 22.0,
    ):
        """光抽运。零幅或零宽时不打开 Pump；到下一次门的间隔由实验安排。"""
        self._check_556_dds(frequency, amplitude, attenuation)
        if duration < 0.0:
            raise ValueError("State preparation duration cannot be negative")
        emit = amplitude > 0.0 and duration > 0.0
        low = self.AOM_556_Probe_Low
        self.AOM_556_Probe_High.sw.off()
        low.sw.off()
        self.ttl_Probe1_2_switch.on()  # TTL22 高：Pump，不打开 Probe1 快门
        self.ttl_556_Pump_Sh.set_o(emit)
        delay(20 * ms)
        low.set(frequency, amplitude=amplitude if emit else 0.0)
        low.set_att(attenuation)
        if emit:
            low.sw.pulse(duration)
        else:
            delay(duration)
        self.ttl_556_Pump_Sh.off()

    @kernel
    def blowaway(
        self,
        frequency: TFloat = 118.509865e6,
        duration: TFloat = 60e-6,
        amplitude: TFloat = 0.95,
        attenuation: TFloat = 31.5,
    ):
        """自旋选择性吹除。开 Pump 快门等 20 ms；发出关闭指令后立即返回，由外层升阱。"""
        self._check_556_dds(frequency, amplitude, attenuation)
        if duration < 0.0:
            raise ValueError("Blowaway duration cannot be negative")
        emit = amplitude > 0.0 and duration > 0.0
        low = self.AOM_556_Probe_Low
        self.ttl_556_Pump_Sh.set_o(emit)
        self.ttl_Probe1_2_switch.on()  # TTL22 高：Pump
        delay(20 * ms)
        low.set(frequency, amplitude=amplitude if emit else 0.0)
        low.set_att(attenuation)
        delay(0.1 * ms)
        if emit:
            low.sw.pulse(duration)
        else:
            delay(duration)
        self.ttl_556_Pump_Sh.off()

    @kernel
    def restore(self, bias_v: TFloat):
        """末拍后退偏置场、关阱，CH6 归零。含阻塞等待，不含基类 initialization()。"""
        self.ramp_bias_field(bias_v, up=False)
        delay(30 * ms)
        self.ttl_399_Probe_Sh.off()
        self.zotino0.set_dac([0.0, -3.0, 0.0, 0.0, 0.0], [0, 1, 2, 3, 4])
        delay(0.15 * ms)
        self.AOM_399_2DMOT.sw.off()
        self.AOM_556_3DMOT.sw.off()
        self.ttl_556_3DMOT_Sh.off()
        self.ttl_556_Pump_Sh.off()
        self.ttl_MindVision_Cam.off()
        delay(1 * us)
        self.ttl_556_Probe2_Sh.off()
        self.AOM_399_zeeman.set(108 * MHz)
        self.AOM_399_zeeman.sw.off()
        self.AOM_759_Switch.sw.off()
        delay(0.1 * ms)
        self.zotino0.set_dac([0.0], [6])
        self.core.wait_until_mu(now_mu())
        delay(200 * ms)
