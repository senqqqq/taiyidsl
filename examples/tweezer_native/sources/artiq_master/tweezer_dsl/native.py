"""主机声明：以源码注册 _TweezerAtoms，不在 Notebook 导入 ARTIQ。"""

from copy import deepcopy
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from functools import partial
from math import isfinite
from pathlib import Path

from taiyidsl import NativeModule, ms, ns

# 独立部署时 tweezer_dsl 是顶层包；从仓库导入时使用同一份源码中的 lib。
if __package__ == "tweezer_dsl":
    from lib import tweezer_parameters as p
else:
    from ..lib import tweezer_parameters as p

MASTER = Path(__file__).resolve().parents[1]
# 按 _GreenMOTbase.build 实际请求的设备名声明，包括别名。TTL14 属于 DSL，不在其中。
RESOURCES = (
    "led2",
    "zotino0",
    "AOM_556_Lock",
    "AOM_399_Push",
    "AOM_578_Shift",
    "AOM_399_Probe",
    "AOM_759_Switch",
    "AOM_399_3DMOT",
    "AOM_399_2DMOT",
    "AOM_556_pump",
    "AOM_399_zeeman",
    "urukul3_ch1",
    "AOM_556_Probe_Low",
    "AOM_556_Probe_High",
    "AOM_556_3DMOT",
    "AOM_556_Raman",
    "ttl_MindVision_Cam",
    "ttl_Camera_Trig",
    "ttl_399_Probe_Sh",
    "ttl_399_Push_Sh",
    "ttl_399_3DMOT_Sh",
    "ttl_556_3DMOT_Sh",
    "ttl13",
    "ttl19",
    "ttl16",
    "ttl22",
    "ttl_HBridge_Direction_NEVER_toggle_with_high_current",
)

# 仅适用本机 ARTIQ 9：1 mu = 1 ns，SPI 粗时钟 8 ns。IO_UPDATE 的细延时
# 在 AD9910.set_mu 末尾向下对齐；原生初始化会检查它是否小于一个粗时钟。
ATT_MU = (33 * 6 + 2) * 8
DDS_MU = ((9 + 33 + 33) * 2 + 6) * 8 + 8


@dataclass
class Settings:
    """新实例独立拷贝公共工作点。数值均用 SI、V、dB；改变后重建实验。"""

    mot: dict = field(default_factory=lambda: {**p.MOT_399, **p.MOT_556})
    trap: dict = field(default_factory=p.TWEEZER.copy)
    # 两个阱深以 trap 为准，避免修改成像阱深后 LAC 仍用旧起点。
    lac: dict = field(
        default_factory=lambda: {
            k: v for k, v in p.LAC.items() if k not in ("trap_v", "blue_trap_v")
        }
    )
    imaging: dict = field(default_factory=p.IMAGING.copy)
    state_prep: dict = field(default_factory=p.STATE_PREP.copy)
    blowaway: dict = field(default_factory=p.BLOWAWAY.copy)
    bias_v: float = p.BIAS_V
    gmc_frequency: float = p.GMC_FREQUENCY


def ticks(seconds, name, step=1):
    """拒绝不在目标网格的时长，而不是静默舍入。"""
    count = Fraction(str(seconds)) * 10**9
    if count < 0 or count % step:
        raise ValueError(f"{name} must be nonnegative on the {step} ns grid")
    return int(count)


def validate(settings):
    """检查一份已拷贝的工作点，在生成任何设备调用之前拒绝无效值。"""
    defaults = Settings()
    for group in ("mot", "trap", "lac", "imaging", "state_prep", "blowaway"):
        values = getattr(settings, group)
        expected = getattr(defaults, group).keys()
        if values.keys() != expected:
            raise ValueError(
                f"{group}: unexpected or missing keys {values.keys() ^ expected}"
            )
        for k, v in values.items():
            if isinstance(v, bool) or not isfinite(v):
                raise ValueError(f"{group}.{k} must be a finite number")
            values[k] = float(v)
    m = settings.mot
    if not (0 < m["f_SWAP_start"] < m["f_SWAP_end"] <= 400e6):
        raise ValueError("Invalid MOT SWAP bounds")
    if not (0.020 <= m["T_compress"] <= 1.0):
        raise ValueError("T_compress must be 20–1000 ms")
    if not all(0 < m[k] <= 400e6 for k in ("f_resonance", "f_SF")):
        raise ValueError("Invalid 556 MOT frequency")
    if not isfinite(settings.bias_v) or not 1e6 <= settings.gmc_frequency <= 400e6:
        raise ValueError("Invalid bias/GMC working point")
    settings.bias_v = float(settings.bias_v)
    settings.gmc_frequency = float(settings.gmc_frequency)
    for group in (
        m,
        settings.lac,
        settings.imaging,
        settings.state_prep,
        settings.blowaway,
    ):
        for key, value in group.items():
            if "frequency" in key and not 1e6 <= value <= 400e6:
                raise ValueError(f"{key} outside DDS range")
            if key.endswith("amplitude") and not 0 <= value <= 1:
                raise ValueError(f"{key} must be in [0, 1]")
            if key.endswith(("attenuation", "_att")) and not 0 <= value <= 31.5:
                raise ValueError(f"{key} outside attenuation range")
            is_voltage = key.startswith("ComField_") or key.endswith(
                ("intensity_v", "_Inten")
            )
            if is_voltage and not -10 <= value < 10:
                raise ValueError(f"{key} outside DAC range")
    trap = settings.trap
    if not -10 <= settings.bias_v < 10 or not all(
        0 < v < 10 for k, v in trap.items() if k.endswith("_v")
    ):
        raise ValueError("Invalid CH1/CH6 voltage")
    if not ticks(trap["ramp_duration"], "ramp_duration", 100):
        raise ValueError("The 100-step ramp must take positive time")
    ticks(trap["settling_time"], "settling_time")
    if not ticks(settings.imaging["duration"], "imaging.duration", 8):
        raise ValueError("Probe illumination must be positive")
    for name in ("state_prep", "blowaway"):
        ticks(getattr(settings, name)["duration"], name + ".duration")
    for name in ("blue_duration", "red_duration"):
        if not ticks(settings.lac[name], name):
            raise ValueError("LAC durations must be positive")
    return settings


def create_atoms(settings, legacy_settings=None):
    """Snapshot one working point. The old (camera, cfg) call keeps zh_2 usable."""
    legacy = legacy_settings is not None
    cfg = validate(deepcopy(legacy_settings if legacy else settings))
    atoms = TweezerAtoms(cfg)
    if legacy:
        # Only the old notebook ends a shot at lower_for_readout(). Record the
        # same trailing operations there, never as a second lifecycle hook.
        atoms.first_image = partial(atoms.image, "pre", clear_first=True)
        atoms.lower_for_pump = atoms.ramp

        def lower_for_readout(start_v, end_v):
            atoms.ramp(start_v, end_v)
            atoms.blowaway()
            atoms.ramp("blowaway", "imaging")
            atoms.image("post")
            atoms.restore()
            atoms.reset_to_idle()

        atoms.lower_for_readout = lower_for_readout
    return atoms


class TweezerAtoms:
    """Host-side defaults and named trap voltages; no experiment or device state."""

    def __init__(self, cfg):
        self._cfg = cfg
        trap = cfg.trap
        light_mu = ticks(cfg.imaging["duration"], "imaging.duration", 8)
        width_mu = 1_000_000 + ATT_MU + 3 * DDS_MU + light_mu + 1_000
        prep_mu = (
            20_000_000
            + DDS_MU
            + ATT_MU
            + ticks(cfg.state_prep["duration"], "state_prep")
        )
        ramp_mu = ticks(trap["ramp_duration"], "ramp_duration", 100) + ticks(
            trap["settling_time"], "settling_time"
        )

        def image_frames(label, clear_first):
            trigger = dict(device="ttl_MindVision_Cam", polarity="positive")
            if clear_first:
                yield dict(trigger, label="clear", width=1 * ms, kind="clear")
            yield dict(trigger, label=label, width=width_mu * ns)

        native = NativeModule.from_package(
            root=MASTER,
            name="atoms",
            entry="lib._TweezerAtoms:_TweezerAtoms",
            resources=RESOURCES,
            build_kwargs=dict(
                mot=cfg.mot, trap=trap, imaging=cfg.imaging, camera_width_mu=width_mu
            ),
            initialize="initialize_atoms",
            finalize="finish_atoms",
            methods={
                "mot": {"timing": "prefix"},
                "load_tweezers": {"timing": "prefix"},
                "lac": {"timing": "prefix"},
                "cooling": {"timing": "prefix"},
                "image": {"timing": ("prefix", "tail"), "frame": image_frames},
                "ramp_and_settle": {
                    "timing": ("prefix", "suffix", "tail"),
                    "duration": ramp_mu * ns,
                },
                "state_prep": {
                    "timing": "timed",
                    "duration": prep_mu * ns,
                    "end_boundary": "Pump shutter close command",
                },
                "blowaway": {"timing": "tail"},
                "restore": {"timing": "tail"},
                "initialization": {"timing": "tail"},
            },
        )
        self._native = native
        self.mot = native.mot
        self.lac = partial(
            native.lac,
            trap_v=trap["imaging_v"],
            blue_trap_v=trap["blue_lac_v"],
            **cfg.lac,
        )
        self.blowaway = partial(native.blowaway, **cfg.blowaway)
        self.restore = partial(native.restore, bias_v=cfg.bias_v)
        self.reset_to_idle = native.initialization

    @property
    def parameters(self):
        return asdict(self._cfg)

    def load_tweezers(self, bias_v=None):
        self._native.load_tweezers(self._cfg.bias_v if bias_v is None else bias_v)

    def cooling(self, frequency=None, wait_before=0.0):
        self._native.cooling(
            self._cfg.gmc_frequency if frequency is None else frequency, wait_before
        )

    def state_prep(self, **overrides):
        params = self._cfg.state_prep | overrides
        if params["duration"] != self._cfg.state_prep["duration"]:
            raise ValueError("Change cfg.state_prep['duration'] and rebuild atoms")
        self._native.state_prep(**params)

    def image(self, label, *, clear_first=False):
        if type(clear_first) is not bool:
            raise TypeError("clear_first must be a fixed boolean")
        self._native.image(clear_first, frame=label)

    def ramp(self, start, end):
        def voltage(value):
            if isinstance(value, str):
                return self._cfg.trap[value + "_v"]
            if not 0 < value < 10:
                raise ValueError("Trap setpoints must be between 0 and 10 V")
            return value

        self._native.ramp_and_settle(voltage(start), voltage(end))
