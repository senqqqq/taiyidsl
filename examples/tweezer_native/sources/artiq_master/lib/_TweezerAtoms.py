"""TaiyiDSL 的原生 ARTIQ 组件；不单独提交到 Dashboard。"""

from artiq.coredevice.urukul import SPIT_ATT_WR, SPIT_DDS_WR
from artiq.experiment import TBool, TFloat, at_mu, delay, kernel, ms, now_mu
from numpy import int64

from lib._TweezerOps import _TweezerOps


class _TweezerAtoms(_TweezerOps):
    """绑定 worker 参数并管理整场初始化和退出；每发读出顺序由实验指定。"""

    def setattr_device(self, key):
        # RF worker 不使用 Master 调度器或独立的钟光 DDS。
        if key not in ("scheduler", "AOM_578_Clock"):
            super().setattr_device(key)

    def build(self, mot, trap, imaging, camera_width_mu):
        super().build()
        # 在内核编译前写入编译快照。基类声明的这些参数仍是 kernel invariants。
        for key, value in mot.items():
            if (
                key not in self.kernel_invariants
                or type(getattr(self, key)) is not float
            ):
                raise ValueError(f"Unknown MOT parameter: {key}")
            setattr(self, key, value)

        self.imaging_v = trap["imaging_v"]
        self.ramp_time = trap["ramp_duration"]
        self.settle_time = trap["settling_time"]
        self.image_time = imaging["duration"]
        self.low_freq = imaging["low_frequency"]
        self.high_freq = imaging["high_frequency"]
        self.image_amp = imaging["amplitude"]
        self.low_att = imaging["low_att"]
        self.high_att = imaging["high_att"]
        self.camera_width_mu = int64(camera_width_mu)

        # 原生时间合约只适用于此工作站的时钟与 SPI 分频。
        if self.core.ref_period != 1e-9 or self.core.ref_multiplier != 8:
            raise ValueError("Probe2 requires a 1 ns RTIO tick and an 8 ns coarse tick")
        if SPIT_DDS_WR != 2 or SPIT_ATT_WR != 6:
            raise ValueError(
                "Urukul SPI timing changed; review the Probe2 timing contract"
            )

    # ---------- 会话初始化 ----------

    @kernel
    def initialize_atoms(self):
        # 生成的根内核已经 reset 并等到了当前时间，写第一个 TTL 前先恢复余量。
        self.core.break_realtime()
        self.close_probe_and_pump()
        self.core.wait_until_mu(now_mu())
        self.core.break_realtime()
        self.init_devices(initial_759_on=True)
        self.init_probe_channels()
        # EEPROM 延时必须落在同一个 8 ns 粗时钟周期内，否则不能沿用本次编译的时长。
        low_delay = self.AOM_556_Probe_Low.sync_data.io_update_delay
        high_delay = self.AOM_556_Probe_High.sync_data.io_update_delay
        if not (0 <= low_delay < 8 and 0 <= high_delay < 8):
            raise ValueError("Probe IO_UPDATE outside declared timing window")

    # ---------- 对外阶段：保留 MOT、装载、LAC、GMC 各自的调用边界 ----------

    @kernel
    def mot(self):
        delay(5 * ms)
        self.prepare_GreenMOT(
            initial_759_on=True,
            final_759_on=True,
            final_556_shutter_open=True,
            setpoint_759=self.imaging_v,
        )

    @kernel
    def cooling(self, frequency: TFloat, wait_before: TFloat = 0.0):
        delay(wait_before)
        self.Gray_Molasses_Cooling(frequency)

    @kernel
    def ramp_and_settle(self, start_v: TFloat, end_v: TFloat):
        self.ramp_tweezer(self.ramp_time, start_v, end_v)
        delay(self.settle_time)

    @kernel
    def image(self, clear_first: TBool = False):
        # 仅在新适配层对齐到下一个粗时钟，使双音 DDS 的对齐不改变相机 TTL 宽度。
        start = ((now_mu() + 7) // 8) * 8
        at_mu(start)
        self.imaging(
            self.image_time,
            self.low_freq,
            self.high_freq,
            self.image_amp,
            self.low_att,
            self.high_att,
            clear_first,
        )
        # 曝光脉冲之前：开快门 20 ms，首拍另有 1 ms 清帧与 100 ms 恢复。
        lead = int64(121000000) if clear_first else int64(20000000)
        if now_mu() - start - lead != self.camera_width_mu:
            raise ValueError("Probe2 camera TTL width differs from the frame plan")

    @kernel
    def finish_atoms(self):
        self.close_probe_and_pump()
        self.ttl_MindVision_Cam.off()
        delay(20 * ms)
