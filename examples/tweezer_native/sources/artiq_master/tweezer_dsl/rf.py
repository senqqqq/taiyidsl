"""RF / Probe2：主机选源、重复与单轮时序。不在导入、构建或编译时操作硬件。"""

from math import isfinite
from random import Random
from time import sleep

from lib.tweezer_parameters import EOM_556_FREQUENCY

from taiyidsl import Experiment, SweepParameter, delay, ms, trig
from tweezer_dsl.native import Settings, create_atoms, ticks


def gate_times():
    """与 RF_TweezerOps 相同的 5 段 × 24 点，单位为秒。"""
    step = 2 * 491.75e-6 / 8
    spacing = (1 - 23 * step) / 4
    widths = [round(i * spacing + j * step, 9) for i in range(5) for j in range(24)]
    Random(20261221).shuffle(widths)
    return widths


def one_shot(exp, atoms, width, emit, powered, prep_to_gate):
    """在 exp.realtime() 内编排；每次调用只记录节点，不调用真实 kernel。"""
    atoms.mot()
    atoms.load_tweezers()
    atoms.lac()
    atoms.cooling()
    atoms.image("pre", clear_first=True)  # 一次原生调用产生 clear、pre 两个触发
    atoms.cooling(wait_before=100 * ms)

    atoms.ramp("imaging", "preparation")
    atoms.state_prep()
    delay(prep_to_gate)

    # 零门宽不发 TTL；零幅点保留完整门宽的暗等待。
    with exp.case(powered, 1), exp.case(emit, 1):
        trig("rf_gate", width=width)
    with exp.case(powered, 0):
        delay("rf_gate", width)

    atoms.ramp("preparation", "blowaway")
    atoms.blowaway()
    atoms.ramp("blowaway", "imaging")
    atoms.image("post")
    atoms.restore()
    atoms.reset_to_idle()


def build_rf(
    *,
    settings=None,
    widths=None,
    shots=5,
    eom_hz=(EOM_556_FREQUENCY,),
    rf_hz=(11972.39,),
    vpp=(1.346,),
    prep_to_gate_s=0.020,
    camera_profile=None,
    rigol=None,
    synthhd=None,
):
    """生成一个可离线编译的实验。扫描轴均为 SI 数值序列，EOM (0,) 表示保持不动。"""
    atoms = create_atoms(settings if settings is not None else Settings())
    widths = gate_times() if widths is None else list(widths)
    eom_hz, rf_hz, vpp = tuple(eom_hz), tuple(rf_hz), tuple(vpp)
    keep_eom = eom_hz == (0,)
    if not keep_eom and any(not isfinite(x) or x <= 0 for x in eom_hz):
        raise ValueError("Only (0,) may leave SynthHD unchanged")
    if any(not isfinite(x) or x <= 0 for x in rf_hz) or any(
        not isfinite(v) or v < 0 for v in vpp
    ):
        raise ValueError("Invalid RF frequency or Vpp")
    for t in widths:
        if ticks(t, "RF gate width") > 10**9:
            raise ValueError("RF gate width exceeds 1 s")
    ticks(prep_to_gate_s, "prep_to_gate_s")
    profile = (
        {"trigger_polarity": "positive", "exposure_control": "trigger_width"}
        if camera_profile is None
        else dict(camera_profile)
    )
    if (
        profile.get("trigger_polarity") != "positive"
        or profile.get("exposure_control") != "trigger_width"
    ):
        raise ValueError(
            "This Probe2 sequence requires positive, trigger-width camera exposure"
        )
    # 原生帧没有编译期绝对起点，显式核对 clear → pre 这段已知最短间隔。
    if (
        float(profile.get("min_trigger_interval_s", 0)) > 0.101
        or float(profile.get("min_rearm_s", 0)) > 0.100
    ):
        raise ValueError("Camera cannot rearm in the 100 ms after Clear")

    # 这些是 session.run 调用进程里的回调，不在实时段内做网络 IO。
    def set_eom(hz):
        current, dbm = synthhd.read_channel(0)
        if current != hz:
            synthhd.configure(0, hz, dbm)
            sleep(0.100)

    has_gate = any(t > 0 for t in widths)

    def set_rf(hz, voltage):
        if voltage > 0 and has_gate:
            rigol.arm(hz, voltage)
        else:
            rigol.disarm()

    exp = Experiment(
        "rf_probe2_eom",
        [],
        parameters={**atoms.parameters, "prep_to_gate_s": prep_to_gate_s},
    )
    if rigol is None or (not keep_eom and synthhd is None):
        exp.call(_offline_only)  # 主机预检：不完整的离线绑定不能作为实机实验提交。
    exp.camera("science", profile=profile)
    eom = SweepParameter("eom_hz", eom_hz, "Hz")
    freq = SweepParameter("rf_hz", rf_hz, "Hz")
    voltage = SweepParameter("rf_vpp", vpp, "")
    powered = SweepParameter("powered", [int(v > 0) for v in vpp], "")
    width = SweepParameter("duration_s", widths, "s")
    emit = SweepParameter("nonzero_width", [int(w > 0) for w in widths], "")
    with exp.average(shots, mode="sequential"), exp.sweep(eom):
        if not keep_eom:
            exp.call(set_eom, eom)
        with exp.sweep(freq), exp.sweep((voltage, powered)):
            exp.call(set_rf, freq, voltage)
            with exp.sweep((width, emit)), exp.realtime():
                one_shot(exp, atoms, width, emit, powered, prep_to_gate_s)
    return exp


def _offline_only():
    raise RuntimeError("Offline plan only: bind the laboratory sources before running")


def run_rf(lab, session, *, rigol, synthhd=None, **options):
    """仅供明确的实机调用，session 须已绑定 science 相机。结束或异常均关掉 RF 源。"""
    if rigol is None:
        raise ValueError("Provide an armed-output-capable Rigol driver")
    if synthhd is None and tuple(options.get("eom_hz", ())) != (0,):
        raise ValueError("Provide SynthHD or explicitly use eom_hz=(0,)")
    if not options.get("camera_profile"):
        raise ValueError("Pass the same verified profile as session.connect_camera")
    compiled = lab.compile(build_rf(rigol=rigol, synthhd=synthhd, **options))
    try:
        return session.run(compiled)
    finally:
        rigol.disarm()
