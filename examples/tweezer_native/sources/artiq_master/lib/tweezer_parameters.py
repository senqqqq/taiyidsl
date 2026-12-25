"""20261221 光镊工作点。仅新 TaiyiDSL 入口读取，原 Dashboard 实验不变。

频率用 Hz，时间用 s，电压用 V，衰减用 dB；DDS 振幅用 0–1。
LAC、IMAGING、STATE_PREP、BLOWAWAY 的键对应 _TweezerOps 的同名方法参数。
这里只保存主机端默认值，不绑定设备、不定义扫描顺序或开关策略。
"""

# 键与 _GreenMOTbase.build 的参数同名。三维补偿均为 EW、NS、UD 的控制电压。
MOT_399 = {
    "ComField_EW_for_399MOT": 0.15,
    "ComField_NS_for_399MOT": -2.559,
    "ComField_UD_for_399MOT": -0.95,
}

MOT_556 = {
    "f_resonance": 102e6,
    "f_SWAP_start": 92e6,
    "f_SWAP_end": 102e6,
    "f_SF": 101.03e6,
    "T_compress": 100e-3,
    "Final_556MOT_Inten": -0.03,  # CH4
    "ComField_EW_for_556MOT": 0.375,
    "ComField_NS_for_556MOT": -2.571,  # 压缩终点，不是释放后的背景补偿
    "ComField_UD_for_556MOT": 1.030,
}

# 759 nm 阱深控制电压（Zotino CH6）。两拍间和 LAC 使用不同的变阱时长。
TWEEZER = {
    "imaging_v": 3.9,
    "blue_lac_v": 1.3,
    "preparation_v": 2.0,
    "blowaway_v": 0.208,
    "ramp_duration": 50e-3,
    "settling_time": 10e-3,
}

# intensity_v 是 556 nm 光强控制电压（CH4），与 DDS 振幅、衰减相互独立。
LAC = {
    "trap_v": TWEEZER["imaging_v"],
    "blue_trap_v": TWEEZER["blue_lac_v"],
    "blue_frequency": 108.432e6,
    "blue_duration": 200e-3,
    "blue_intensity_v": -0.75,
    "blue_amplitude": 0.9,
    "blue_attenuation": 31.5,
    "red_frequency": 95.43e6,
    "red_duration": 100e-3,
    "red_intensity_v": -0.05,
}

BIAS_V = 7.23  # CH1 实验偏置，不是 MOT 释放时的背景补偿。
GMC_FREQUENCY = 107.506e6
EOM_556_FREQUENCY = 4453.420e6  # SynthHD A 路

# 恒定 Probe2，两拍共用。duration 是照明时间，不是相机 TTL 高电平宽度。
IMAGING = {
    "duration": 50e-3,
    "low_frequency": 95.471285e6,
    "high_frequency": 106.841482e6,
    "amplitude": 0.6,
    "low_att": 31.5,
    "high_att": 31.5,
}

STATE_PREP = {
    "frequency": 107.114900e6,
    "duration": 15e-6,
    "amplitude": 0.50,
    "attenuation": 22.0,
}

BLOWAWAY = {
    "frequency": 118.509865e6,
    "duration": 60e-6,
    "amplitude": 0.95,
    "attenuation": 31.5,
}
