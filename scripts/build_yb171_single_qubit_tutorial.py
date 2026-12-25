"""Build the Chinese fixed-array single-qubit tune-up tutorial."""

# Notebook Markdown tables and Chinese teaching text retain their rendered lines.
# ruff: noqa: E501

from pathlib import Path
from textwrap import dedent, indent

import nbformat
from tutorial_notebook_format import write_formatted_notebook

ROOT = Path(__file__).resolve().parents[1]
DESTINATION = ROOT / "docs/tutorials/yb171_single_qubit_tuneup_zh.ipynb"


def add_cell(cells, kind, cell_id, source):
    factory = (
        nbformat.v4.new_markdown_cell
        if kind == "markdown"
        else nbformat.v4.new_code_cell
    )
    cells.append(factory(dedent(source).strip(), id=cell_id))


def common_setup(cells):
    add_cell(
        cells,
        "markdown",
        "intro",
        """
        # ¹⁷¹Yb 单比特调参 · 全局 RF 与 578 nm 钟跃迁

        一只 `q0` 描述阵列中所有已装载原子共同经历的门。RF 在选定偏置场下耦合基态的两个核自旋分量；钟光从制备好的一个核自旋分量驱动 ¹S₀ ↔ ³P₀。每次曝光拍下整片固定光镊阵列，分析时再按格点拆分。

        先执行下面的公共设置，然后可单独运行任一实验小节。每节依次定义门、编译与查看时序、采集或回放归档。默认离线，只导出控制程序和时序图。

        | | 实验顺序 |
        |---|---|
        | RF | 共振 → 脉宽 Rabi → 振幅 Rabi → chevron → Ramsey → 二维 Ramsey → Hahn echo → 误差放大 → XY RB → X＋virtual-Z RB |
        | Clock | 共振 → 脉宽 Rabi → 振幅 Rabi → chevron → Ramsey → 二维 Ramsey → Hahn echo → 误差放大 → 重复 π 脉冲对与等时暗对照 |
        """,
    )
    add_cell(
        cells,
        "markdown",
        "lab-config",
        """
        ## 实验台配置

        用项目的 Python 3.12 Jupyter 内核，从本仓库中打开本文件。`ARTIQ_MASTER` 指向实验室 atom-control 检出中的 `artiq-master` 源码目录，本例从中读取受信任的设备表与原生源码。`ARTIQ_PYTHON` 是运行硬件 worker 的 Python 可执行文件，需安装匹配版本的 ARTIQ、TaiyiDSL 和 Spectrum 驱动。离线编译由当前 Jupyter 内核完成。

        把卡序列号、时钟源和曝光配置改为台架实值。默认两卡使用内部 PLL，导出的是未经校正的 AWG 设定值。TTL20、TTL21 同时发出仅提供共同的启动命令；若要保证卡间物理相位关系，还要有共同参考和实测延迟。每个实验只在一张卡上施加相干脉冲。
        """,
    )
    add_cell(
        cells,
        "code",
        "settings",
        """
        import os
        import sys
        from html import escape
        from pathlib import Path
        from runpy import run_path

        import matplotlib
        matplotlib.use("Agg")
        import numpy as np
        from IPython.display import HTML, Image, display

        from taiyidsl import (
            DeviceSetup, Experiment, LabConfig, Qubit, Square, SweepParameter,
            deg, delay, generate_rb_sequences, kHz, MHz, ms, play, reset_phase, us,
        )

        ROOT = next(p for p in (Path.cwd(), *Path.cwd().parents) if (p / "src/taiyidsl").is_dir())
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))

        ARTIQ_MASTER = Path(os.getenv("TAIYIDSL_ARTIQ_MASTER", ROOT / "output/native_lab_sources/artiq-master"))
        DEVICE_DB_FILE = ARTIQ_MASTER / "device_db.py"
        ARTIQ_PYTHON = os.getenv("TAIYIDSL_ARTIQ_PYTHON")  # 或填硬件 worker 的 python 路径
        OUT = ROOT / "output/yb171_single_qubit_tuneup/experiments"
        LIVE = False
        ACQUIRE = {"rf_spectroscopy"}  # LIVE=True 时只采集集合中列出的实验
        ARCHIVES = {}  # 回放示例 {"rf_spectroscopy": Path("D:/runs/本次运行目录")}
        SHOTS = 20

        CARD_SERIALS = ("OFFLINE_CARD0", "OFFLINE_CARD1")
        CLOCK_POLICY = "internal_pll_bench"  # 共用 125 MHz 外参考时填 "external_reference"
        CAMERA_TIMING = dict(exposure_s=201 * ms, rearm_s=50 * ms)
        CAMERA_BACKEND = "dcam"  # 参考程序使用 qCMOS，TTL5 在设备表中的历史别名含 MindVision
        EXPOSURE_CONTROL = "trigger_width"  # 固定曝光模式填 "fixed"
        OPTICAL_HZ_PER_AWG_HZ = None  # 实测后填写，clock 的二维数据表将同时显示光学失谐
        RF_BRIGHT_IS_RETURN = True  # 先用已知初态与翻转态标定吹除分支
        # signal 与 background 为同一原图上的 (x0, y0, x1, y1)，右、下边界不包含。
        # 将背景框放在附近的空白区域。示例像素坐标、净积分阈值都要用本机荧光图替换。
        SITES = {
            "s0": {"signal": (20, 20, 27, 27), "background": (20, 29, 27, 36), "threshold": 1500},
            "s1": {"signal": (40, 20, 47, 27), "background": (40, 29, 47, 36), "threshold": 1500},
        }
        """,
    )
    add_cell(
        cells,
        "markdown",
        "device-db-notes",
        """
        ### 直接导入实验室的 `device_db.py`

        保留设备表里的别名、Urukul、Zotino 和相机记录，供原生 ARTIQ 组件使用。在 descriptor 里只描述三路门信号和两张卡的触发接线。
        """,
    )
    add_cell(
        cells,
        "code",
        "device-db",
        """
        device_db = run_path(str(DEVICE_DB_FILE))["device_db"]
        print(DEVICE_DB_FILE, len(device_db), "条设备记录")
        """,
    )
    add_cell(
        cells,
        "code",
        "routing",
        """
        card = dict(model="M4i.6631-x8", sample_rate_hz=1_250_000_000, output_range_mv=500,
                    clock_policy=CLOCK_POLICY, trigger_latency_samples=64)
        spec_db = {
            "card0": dict(card, address="/dev/spcm0", serial_number=CARD_SERIALS[0], active_channels=[0]),
            "card1": dict(card, address="/dev/spcm1", serial_number=CARD_SERIALS[1], active_channels=[0, 1]),
        }
        descriptor = {
            "backend": "artiq_spectrum",
            "instruments": {
                "core": {"kind": "artiq", "device": "core"},
                "card0": {"kind": "spectrum", "device": "card0"},
                "card1": {"kind": "spectrum", "device": "card1"},
            },
            "channels": {
                "rf":      {"instrument": "card0", "channel": 0, "sharing": "global"},
                "clock":   {"instrument": "card1", "channel": 0, "sharing": "global"},
                "rydberg": {"instrument": "card1", "channel": 1},
            },
            "signals": {"q0": {"rf": "rf", "clock": "clock", "rydberg": "rydberg"}},
            "sync_groups": {"gates": {"cards": ["card0", "card1"],
                                      "triggers": {"card0": "ttl20", "card1": "ttl21"},
                                      "output_basis": "setpoints_only"}},
        }
        setup = DeviceSetup.from_descriptor(descriptor, device_db=device_db, spec_db=spec_db)
        display(setup.connections(), setup.trigger_connections())
        """,
    )
    add_cell(
        cells,
        "markdown",
        "drive-settings",
        """
        ### 三个驱动的参数

        下表对应的数值是供离线编译的起点。RF 的中心频率随偏置场变化；clock 的频率指 card1 CH0 的电载频。将测到的共振和 π、π/2 标定值填回本格，重新运行本格并重建所选实验。振幅单位为 AWG 满量程的比例。Rydberg 在此仅预留端口。

        | 驱动角色 | `q0.signal(role)`，供 `play` 使用 | 驱动参数的 `frame` 标签 | `q0.drive_frame(role)`，供相位指令使用 |
        |---|---|---|---|
        | rf | `q0.rf` | `spin` | `q0` |
        | clock | `q0.clock` | `clock_control` | `q0__phase__clock_control` |
        | rydberg | `q0.rydberg` | `rydberg_control` | `q0__phase__rydberg_control` |

        `drive_frame` 是 `Qubit` 的方法。`reset_phase(frame)` 接收已解析的帧标识。对本例的 RF，`q0.drive_frame("rf") == q0.phase_frame(q0.parameters.rf.frame) == "q0"`。`spin` 沿用 qubit 的 uid，其他标签以 qubit uid 为作用域。同一个 qubit 上的两个驱动只有声明相同的帧标签才共享这项控制相位。[Qubit 的帧与信号](../../src/taiyidsl/config/models.py) · [相位指令](../../src/taiyidsl/dsl/instructions.py)
        """,
    )
    add_cell(
        cells,
        "code",
        "qubit",
        """
        q0 = Qubit(
            "q0", signals={"rf": "q0.rf", "clock": "q0.clock", "rydberg": "q0.rydberg"},
            parameters={
                "rf": dict(frequency=200 * kHz, pi_duration=64 * us, pi2_duration=32 * us,
                           pi_amplitude=0.25, pi2_amplitude=0.25, frame="spin"),
                "clock": dict(frequency=80 * MHz, pi_duration=32 * us, pi2_duration=16 * us,
                              pi_amplitude=0.30, pi2_amplitude=0.30, frame="clock_control"),
                "rydberg": dict(frequency=70 * MHz, pi_duration=2 * us, pi2_duration=1 * us,
                                pi_amplitude=0.0, pi2_amplitude=0.0, frame="rydberg_control"),
            },
        )
        rf, clock = q0.parameters.rf, q0.parameters.clock
        lab = LabConfig(setup, qubits=[q0], artiq_python=ARTIQ_PYTHON, emulation=not LIVE)
        """,
    )
    add_cell(
        cells,
        "markdown",
        "imaging",
        """
        ### 同一个 atoms 组件与相机连接

        每发依次执行 **固定光镊装载 → `pre` 装载图 → 再冷却及光抽运 → 全局门 → 态选择 → `post` 末图**。两次 `atoms.fluorescence(...)` 使用同一 556 nm 照明与 TTL5 正脉冲。参考曝光高电平 201 ms，先留 1 ms 再照明 200 ms；两次曝光都留相机恢复时间。相机服务按帧标签归档。原台架参考源码只启用过一次荧光曝光，采用双帧时用空阱、已知装载和无驱动参考测出双帧存活率与阈值。

        `frame="pre"` / `"post"` 给 DSL 的相机计划标记帧。对应的原生 ARTIQ 方法签名是 `fluorescence(self)`。旧 RF 教程的 `RFAtoms.take_image()` 只发相机诊断触发。另一个原生教学模块 `Imaging` 仍提供 `clear()` 和 `take_image()`。这里重新实现了格点荧光曝光。当前每发只有两次相机触发，默认 50 ms 的再武装等待期间没有 Clear 脉冲。台架参考 `20261120/tweezer_556_fluorescence.py` 在第一张图前另发 1 ms 清帧，随后等 20 ms。若所用相机模式需要该弃帧，需要同步改原生触发、登记 `kind="clear"`，并更新分析中固定的 pre/post 槽位，使像素与标签保持对应。[旧 RF 诊断触发](../../examples/artiq_spectrum/yb171_rf_stages.py) · [含 Clear 的教学模块](../../examples/artiq_spectrum/native_stages/imaging.py) · [原生帧声明](../../src/taiyidsl/dsl/camera.py)

        RF 末图之前执行自旋选择性吹除。Clock 直接拍可见基态原子，末图暗的格点可能已经激发或已经丢失。每格点用两帧均有效且 `pre` 亮的 shots 作分母，其中 `post` 也亮的次数作分子。阵列值由亮计数和有效装载数汇总。统计表同时保留各格点，便于观察场强和频率的不均匀性。[原生成像实现](../../examples/artiq_spectrum/yb171_single_qubit_atoms.py) · [格点分析](../../examples/artiq_spectrum/yb171_single_qubit_analysis.py)

        **RF 如何得到自旋对比。** 两个核自旋都在 ¹S₀ 流形，普通占据图只告诉我们格点上有无亮原子。Jenkins 等先吹走 ¹S₀ 的 $m_F=+1/2$，随后拍剩下的 $m_F=-1/2$，在 Rabi 测量中另取无吹除参考测存活。Norcia 等在 500 G 偏置场下分辨循环跃迁，直接选择性成像一个核自旋分量，同时保留另一个分量。也可以先把一支转移到亚稳态，保护它免受基态成像光照射。本例选吹除，哪支对应制备态要用两种已知自旋分别标定。[Jenkins 等，§IV、图 3](https://doi.org/10.1103/PhysRevX.12.021027) · [Norcia 等，图 1(b)](https://doi.org/10.1103/PhysRevX.13.041034) · [Lis 等，图 4](https://arxiv.org/pdf/2305.19266#page=6)

        **Clock 如何区分激发与丢失。** 在 ¹S₀ ↔ ³P₀ 编码下，556 nm 成像时若关闭回泵、³P₀ 在曝光内保持暗，末图亮就能报告基态返回。`pre` 只确认最初占据。若需判定一个暗格点里是否仍有激发态原子，可在态判别图之后回泵并补拍存活图，成像损失与回泵效率都要标定。Li 等在 ¹⁷¹Yb 光镊的钟 π 和 2π 脉冲测量中，依次拍基态初图、施加钟脉冲、拍基态末图，再回泵、光抽运并拍第三张图，按最终存活筛选。另一种选择是主动移除基态再测激发数。例如 Hinkley 等的 ¹⁷¹Yb 光晶格钟在测基态荧光时移除基态原子，回泵后再测原激发态的人口。[Li 等，图 2(b)](https://doi.org/10.1038/s41567-025-03022-4) · [作者稿图 S8](https://arxiv.org/pdf/2502.17406#page=15) · [Hinkley 等，补充材料](https://arxiv.org/pdf/1305.5869#page=5)
        """,
    )
    add_cell(
        cells,
        "code",
        "session",
        """
        from examples.artiq_spectrum.yb171_single_qubit_native import camera_profile, create_atoms

        atoms = create_atoms(ARTIQ_MASTER, **CAMERA_TIMING)
        profile = camera_profile(backend=CAMERA_BACKEND, exposure_control=EXPOSURE_CONTROL, **CAMERA_TIMING)
        if "session" not in globals():
            session = None
        if LIVE and session is None:
            session = lab.connect()
            try:
                session.connect_camera("science", profile=profile)
            except BaseException:
                session.close()
                session = None
                raise
        """,
    )
    add_cell(
        cells,
        "markdown",
        "use",
        """
        ### 每节的读法

        `gate_pulses` 从当前驱动参数构造 π 和 π/2 方脉冲，门顺序直接写在各实验里。每发进入 `triggered_sequence` 就调用一次 `reset_phase(q0.drive_frame(...))`。默认载波从该序列入口起算，此调用也清除继承的虚 Z 和调制相位；同一发的脉冲间保留相位演化。原子的初态由光抽运制备，原子处的光相位稳定性取决于激光和光路。

        运行“编译与时序”格可查看任一扫描点的时序。“采集与分析”格复用上面的 session，也可从 `ARCHIVES` 回放已完成的单场运行目录（内含 `execution_receipt.json`）。分析输出包括格点亮暗计数、每点有效装载数、阵列曲线和相应的拟合或热图。`result["site_fits"]` 可直接比较各站共振和脉冲标定。回放一场运行后，可用 `plot_site(result, "s0")` 选择单站曲线或二维图。初次标定时应检查各站点的亮暗直方图及 no-drive 参考。
        """,
    )
    add_cell(
        cells,
        "code",
        "helpers",
        """
        from examples.artiq_spectrum.yb171_single_qubit_analysis import (
            analyze_run,
            plot_site,  # noqa: F401 - 在交互内核中供查看单个格点。
        )

        def gate_pulses(drive):
            pi = Square(drive.pi_duration, amplitude=drive.pi_amplitude, frequency=drive.frequency)
            half = Square(drive.pi2_duration, amplitude=drive.pi2_amplitude, frequency=drive.frequency)
            return pi, half

        def show_sheet(path):
            relative = os.path.relpath(path, ROOT / "docs/tutorials").replace(os.sep, "/")
            display(HTML(f'<a href="{escape(relative, quote=True)}">打开本次编译的交互时序图</a>'))
            print(path)

        def show_result(result, optical_scale=None):
            points = result["points"]
            if optical_scale is not None and "detuning_hz" in points:
                points = points.assign(optical_detuning_hz=optical_scale * points.detuning_hz)
            display(points, result["sites"], result["site_fits"])
            display({k: v for k, v in result["summary"].items() if k not in {"sources", "sites"}})
            display(Image(filename=str(result["plot"])))
        """,
    )
    add_cell(
        cells,
        "markdown",
        "rb-design",
        """
        ### RF RB 共用的随机序列

        XY 和 X＋virtual-Z 两个实验使用同一组随机编号和恢复门。对一个给定的 Clifford，把它在对应表中的短字按时间顺序播放。如输入虚拟 Rz(θ)，RF 驱动帧执行 `shift_phase(q0.drive_frame("rf"), -θ)`。单位 Clifford 是空字，深度 0 仍拍两帧。拟合时先按随机序列求返回率，在每个深度对序列等权，再拟合 A·pᵐ＋B。实际测量可增加深度与随机序列数，直到足以分辨衰减。[两套分解与脉冲发射](../../examples/artiq_spectrum/yb171_single_qubit_rb.py)
        """,
    )
    add_cell(
        cells,
        "code",
        "rb-common",
        """
        from examples.artiq_spectrum.yb171_single_qubit_rb import XY, XVZ, emit_rf_word

        RB_DEPTHS, RB_SEQUENCES, RB_SEED = (0, 1, 2, 4, 8, 16), 4, 171
        circuits = generate_rb_sequences(RB_DEPTHS, sequence_count=RB_SEQUENCES, seed=RB_SEED, num_qubits=1)
        depth = SweepParameter("depth", RB_DEPTHS, "")
        sequence_id = SweepParameter("sequence_id", range(RB_SEQUENCES), "")
        logical_circuits = [
            dict(depth=c.length, sequence_id=c.sequence, indices=list(c.clifford_indices), recovery=c.recovery_index)
            for c in circuits
        ]
        rb_metadata = dict(seed=RB_SEED, circuits=logical_circuits)
        print("同一 Clifford 的两种分解示例", XY[3], XVZ[3])
        """,
    )


ANALYSIS_AXES = {
    "spectroscopy": ("frequency_hz",),
    "length_rabi": ("duration_s",),
    "amplitude_rabi": ("amplitude",),
    "chevron": ("detuning_hz", "duration_s"),
    "ramsey": ("dark_s",),
    "ramsey_2d": ("detuning_hz", "dark_s"),
    "echo": ("total_dark_s",),
    "error_amplification": ("amplitude", "pairs"),
    "rb": ("depth", "sequence_id"),
    "return": ("pairs", "driven"),
}


def write_series(cells, role):
    is_rf = role == "rf"
    label = "RF" if is_rf else "Clock"
    first = 1 if is_rf else 11
    count = 0
    det_step = 4000 if is_rf else 8000
    dark_step = 32 if is_rf else 16

    def add(kind, title, note, settings, inputs, sweeps, gates, *, basis=None):
        nonlocal count
        name = f"{role}_{kind}" if basis is None else f"rf_rb_{basis.lower()}"
        cell_id = name.replace("_", "-")
        add_cell(
            cells,
            "markdown",
            cell_id + "-note",
            f"### {first + count}. {label} {title}\n\n{note}",
        )
        count += 1
        arguments = ", ".join(("q0", "atoms", "profile", "shots", *inputs.split()))
        call_args = arguments.replace("profile, shots,", "profile, SHOTS,")
        contexts = [
            'exp.average(shots, mode="cyclic")',
            *[f"exp.sweep({s})" for s in sweeps],
            "exp.realtime()",
        ]
        with_axes = (
            "    with (\n"
            + "\n".join(f"        {context}," for context in contexts)
            + "\n    ):"
        )
        constructor = f'    exp = Experiment("{name}", [q0])'
        if basis:
            constructor = f'    exp = Experiment("{name}", [q0], metadata=dict(rb_metadata, basis="{basis}"))'
        settings = dedent(settings).strip()
        gates = dedent(gates).strip()
        builder = [
            f"def build_{name}({arguments}):",
            constructor,
            '    exp.camera("science", profile=profile)',
            with_axes,
            "        atoms.load()",
            '        atoms.fluorescence(frame="pre")',
            "        atoms.prepare()",
            '        with exp.triggered_sequence(group="gates"):',
            f'            reset_phase(q0.drive_frame("{role}"))',
            indent(gates, "            "),
        ]
        if is_rf:
            builder.append("        atoms.blowaway()")
        builder += ['        atoms.fluorescence(frame="post")', "    return exp"]
        define = (
            settings
            + "\n\n"
            + "\n".join(builder)
            + f"\n\n{name} = build_{name}({call_args})"
        )
        add_cell(cells, "code", cell_id + "-define", define)
        compiled = "c_" + name
        add_cell(
            cells,
            "code",
            cell_id + "-compile",
            f"""
            {compiled} = lab.compile({name})
            directory = OUT / {name}.name
            {compiled}.export(directory)
            show_sheet({compiled}.visualize(directory / "timing.html"))
        """,
        )
        bright = ", bright_is_return=RF_BRIGHT_IS_RETURN" if is_rf else ""
        scale = (
            ", optical_scale=OPTICAL_HZ_PER_AWG_HZ"
            if not is_rf and "detuning_hz" in ANALYSIS_AXES[kind]
            else ""
        )
        add_cell(
            cells,
            "code",
            cell_id + "-run",
            f"""
            run_dir = ARCHIVES.get({name}.name)
            if LIVE and {name}.name in ACQUIRE:
                receipt = session.run({compiled})
                run_dir = session.directory / receipt["run_id"]
            if run_dir is not None:
                result = analyze_run(run_dir, SITES, kind="{kind}", axes={ANALYSIS_AXES[kind]!r},
                                     expected_experiment={name}.name{bright})
                show_result(result{scale})
        """,
        )

    if is_rf:
        add_cell(
            cells,
            "markdown",
            "rf-title",
            """
            ## 全局 RF 核自旋门

            先找共振，再确定脉冲面积、相干时间和重复门性能。以下各点的观测量均为初始已装载条件下的末图亮概率。
            """,
        )
    else:
        add_cell(
            cells,
            "markdown",
            "clock-title",
            """
            ## 全局 578 nm 钟跃迁

            以下所有门播放在 card1 CH0。RF 吹除步骤在这里省去，末图直接记录可见的 ¹S₀ 原子。频谱和失谐以 AWG 电频率标示。实验测得光路的频率系数后，Δν光 = `OPTICAL_HZ_PER_AWG_HZ` × Δf卡；双程和衍射级次会影响这个系数。
            """,
        )

    add(
        "spectroscopy",
        "共振谱",
        "固定探测脉宽和振幅，扫描载频。用谱线中心更新驱动的 `frequency`，并把各格点的中心与全阵列结果比较。",
        f"""
            frequency = SweepParameter("frequency_hz", {role}.frequency + np.arange(-5, 6) * {det_step}, "Hz")
            probe = Square({role}.pi_duration, amplitude={role}.pi_amplitude, frequency=frequency)
            """,
        "frequency probe",
        ("frequency",),
        f"""
            play(q0.{role}, probe)
            """,
    )

    add(
        "length_rabi",
        "Length Rabi · 扫脉宽",
        "固定共振频率和振幅，扫描从零开始的脉宽。用振荡周期求 π、π/2 脉宽；将结果写回公共驱动参数再重建后续实验。",
        f"""
            pi_us = round({role}.pi_duration * 1e6)
            width = SweepParameter("duration_s", [round(pi_us * i / 8) for i in range(17)], "us")
            probe = Square(width, amplitude={role}.pi_amplitude, frequency={role}.frequency)
            """,
        "width probe",
        ("width",),
        f"""
            play(q0.{role}, probe)
            """,
    )

    add(
        "amplitude_rabi",
        "Amplitude Rabi · 扫振幅",
        "固定脉宽，从零扫描 AWG 归一化振幅。用振荡确定此脉宽对应的 π、π/2 振幅；改变工作脉宽后需重新标定。",
        f"""
            amplitude = SweepParameter("amplitude", np.linspace(0, min(1.0, 2 * {role}.pi_amplitude), 17), "")
            probe = Square({role}.pi_duration, amplitude=amplitude, frequency={role}.frequency)
            """,
        "amplitude probe",
        ("amplitude",),
        f"""
            play(q0.{role}, probe)
            """,
    )

    add(
        "chevron",
        "Rabi chevron · 电失谐 × 脉宽",
        "扫载频相对中心的偏移和脉宽，画两维的条件亮概率。用共振附近的截面核对 π 脉宽，并比较各格点的共振偏移。",
        f"""
            offsets = np.arange(-2, 3) * {det_step}
            detuning = SweepParameter("detuning_hz", offsets, "Hz")
            frequency = SweepParameter("frequency_hz", {role}.frequency + offsets, "Hz")
            pi_us = round({role}.pi_duration * 1e6)
            width = SweepParameter("duration_s", [round(pi_us * i / 4) for i in range(9)], "us")
            probe = Square(width, amplitude={role}.pi_amplitude, frequency={role}.frequency)
            """,
        "detuning frequency width probe",
        ("(detuning, frequency)", "width"),
        f"""
            play(q0.{role}, probe, frequency=frequency)
            """,
    )

    add(
        "ramsey",
        "Ramsey · 固定失谐扫暗时间",
        "两次同轴 π/2 均有相同的小失谐。第一束制备叠加态，第二束读出随暗时间积累的相对相位。用衰减振荡估计条纹频率与 T₂*。",
        f"""
            _, half = gate_pulses({role})
            frequency = {role}.frequency + {det_step}
            dark = SweepParameter("dark_s", range(0, {25 * dark_step}, {dark_step}), "us")
            """,
        "dark half frequency",
        ("dark",),
        f"""
            play(q0.{role}, half, frequency=frequency)
            delay(dark)
            play(q0.{role}, half, frequency=frequency)
            """,
    )

    add(
        "ramsey_2d",
        "二维 Ramsey · 电失谐 × 暗时间",
        "扫描两只半脉冲共同的电失谐和中间暗时间。只通过载频设置失谐，第二束脉冲保留同一参考相位。",
        f"""
            _, half = gate_pulses({role})
            offsets = np.arange(-2, 3) * {det_step}
            detuning = SweepParameter("detuning_hz", offsets, "Hz")
            frequency = SweepParameter("frequency_hz", {role}.frequency + offsets, "Hz")
            dark = SweepParameter("dark_s", range(0, {13 * dark_step}, {dark_step}), "us")
            """,
        "detuning frequency dark half",
        ("(detuning, frequency)", "dark"),
        f"""
            play(q0.{role}, half, frequency=frequency)
            delay(dark)
            play(q0.{role}, half, frequency=frequency)
            """,
    )

    add(
        "echo",
        "Hahn echo · 扫总暗时间",
        "Xπ/2 — T/2 — Yπ — T/2 — (−Xπ/2)。理想共振条件下末束把原子送回初态。扫描坐标记录总暗时间 T，两个间隔使用和它配对的 T/2。",
        f"""
            pi, half = gate_pulses({role})
            times_us = np.arange(17) * {2 * dark_step}
            total = SweepParameter("total_dark_s", times_us, "us")
            gap = SweepParameter("half_gap_s", times_us // 2, "us")
            """,
        "total gap pi half",
        ("(total, gap)",),
        f"""
            play(q0.{role}, half)
            delay(gap)
            play(q0.{role}, pi, phase=90 * deg)
            delay(gap)
            play(q0.{role}, half, phase=180 * deg)
            """,
    )

    add(
        "error_amplification",
        "误差放大 · π 脉冲振幅",
        "先打一束已标定的 Xπ/2，再打 N 对同相的待校准 Xπ。理想 π 工作点上各条 N 曲线应回到 N=0 的中线；小面积误差使偏离随 N 放大。",
        f"""
            _, half = gate_pulses({role})
            amplitude = SweepParameter("amplitude", np.linspace(0.90 * {role}.pi_amplitude, min(1, 1.10 * {role}.pi_amplitude), 9), "")
            pairs = SweepParameter("pairs", (0, 1, 2, 4), "")
            trial = Square({role}.pi_duration, amplitude=amplitude, frequency={role}.frequency)
            """,
        "amplitude pairs half trial",
        ("amplitude", "pairs"),
        f"""
            play(q0.{role}, half)
            with exp.repeat(pairs):
                play(q0.{role}, trial)
                play(q0.{role}, trial)
            """,
    )

    if is_rf:
        for basis, description, note in (
            (
                "XY",
                "XY",
                "从同一组冻结的逻辑序列中取出各 Clifford 和恢复门，按库内 XY 字表播放物理的 X/Y 转动。深度 m 只计随机 Clifford。",
            ),
            (
                "XVZ",
                "X＋virtual-Z",
                "将同一批 Clifford 编号及恢复门在 X＋virtual-Z 字表中展开。X 是物理脉冲，Z 更新同一 RF 帧，后续 X 继承该相位。可将两个归档的同深度、同序列编号成对比较。",
            ),
        ):
            add(
                "rb",
                f"Clifford RB · {description} 分解",
                note,
                "pi, half = gate_pulses(rf)",
                "depth sequence_id circuits pi half rb_metadata",
                ("depth", "sequence_id"),
                f"""
                for circuit in circuits:
                    with exp.case(depth, circuit.length), exp.case(sequence_id, circuit.sequence):
                        for index in (*circuit.clifford_indices, circuit.recovery_index):
                            emit_rf_word(q0, {basis}[index], pi, half)
                """,
                basis=basis,
            )
    else:
        add(
            "return",
            "重复 π 脉冲对 · 基态返回",
            "同相的两个钟 π 脉冲构成一次理想返回。每个 N 都测量零振幅暗对照和正常驱动两支。两支使用相同的卡触发、脉冲时长和读出边界。对比基态亮概率，观察长期俘获与脉冲误差的贡献；另用原子确认零设定下的光路消光。N=0 给出初态读出参考。",
            """
                pi, _ = gate_pulses(clock)
                pairs = SweepParameter("pairs", (0, 1, 2, 4, 8, 12), "")
                driven = SweepParameter("driven", (0, 1), "")
                amplitude = SweepParameter("pulse_amplitude", (0, clock.pi_amplitude), "")
                """,
            "pairs driven amplitude pi",
            ("pairs", "(driven, amplitude)"),
            """
                with exp.repeat(pairs):
                    play(q0.clock, pi, amplitude=amplitude)
                    play(q0.clock, pi, amplitude=amplitude)
                """,
        )


def main():
    cells = []
    common_setup(cells)
    write_series(cells, "rf")
    write_series(cells, "clock")
    add_cell(
        cells,
        "markdown",
        "finish",
        """
        ## 结束本班次

        完成所选实验后释放相机和两张卡。各运行的 TIFF、帧索引、执行回执及格点分析可从 `ARCHIVES` 再次读取。
        """,
    )
    add_cell(
        cells,
        "code",
        "close",
        """
        if session is not None:
            session.close()
            session = None
        """,
    )
    notebook = nbformat.v4.new_notebook(cells=cells)
    notebook.metadata.kernelspec = dict(
        display_name="Python 3 (ipykernel)", language="python", name="python3"
    )
    notebook.metadata.language_info = dict(name="python", version="3.12")
    write_formatted_notebook(notebook, DESTINATION)


if __name__ == "__main__":
    main()
