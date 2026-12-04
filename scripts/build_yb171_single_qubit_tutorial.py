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

        若要检查编号、门串和恢复门的来历，可直接运行教程末尾的 [单比特 RB 推导附录](#rf-rb-derivation)。附录的矩阵计算可以在全新内核独立运行。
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


def rb_appendix(cells):
    def note(cell_id, source):
        add_cell(cells, "markdown", "rb-appendix-" + cell_id, source)

    def code(cell_id, source):
        add_cell(cells, "code", "rb-appendix-" + cell_id, source)

    note(
        "title",
        r"""
        <a id="rf-rb-derivation"></a>

        ## 附录 · 逐步计算单比特 RF 随机基准测试（RB）

        从这个标题开始顺次运行即可。先在纸面上定义旋转，再生成第 9、10 节所用的两张门表和同一批随机序列。第 5 步用另一种矩阵表示逐门验算。最后把格点计数算成 RB 衰减。仅“与实验对照”一格会读取前面实验的变量，整章都不会连接仪器。

        ### 1. 选定坐标和乘法顺序

        用列向量 $(x,y,z)^T$ 表示 Bloch 向量。门矩阵的三列分别是 $X,Y,Z$ 三根轴旋转后的方向。例如 $R_x(+\pi/2)$ 把 $+Y$ 转到 $+Z$，把 $+Z$ 转到 $-Y$。门串从左往右播放，先 X 后 Y 的矩阵是 $R_y R_x$。Clifford 把 Pauli 轴映到带正负号的 Pauli 轴，整体量子相位在这张三维图里自动消去。
        """,
    )
    code(
        "rotations",
        """
        from collections import deque

        import numpy as np
        import pandas as pd
        from IPython.display import display

        I3 = np.eye(3, dtype=int)
        Rx90 = np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0]])
        Ry90 = np.array([[0, 0, 1], [0, 1, 0], [-1, 0, 0]])
        Rz90 = np.array([[0, -1, 0], [1, 0, 0], [0, 0, 1]])
        rotation = {
            "x90": Rx90, "xm90": Rx90.T, "y90": Ry90, "ym90": Ry90.T,
            "x180": Rx90 @ Rx90, "y180": Ry90 @ Ry90,
            "z90": Rz90, "zm90": Rz90.T, "z180": Rz90 @ Rz90,
        }

        def word_rotation(word):
            total = I3
            for gate in word:
                total = rotation[gate] @ total     # 新门从左乘上来
            return total
        """,
    )
    note(
        "xy-note",
        """
        ### 2. 生成 XY 分解，同时固定 24 个编号

        $X$ 的像有六种，垂直于它的 $Y$ 的像有四种，右手规则随即确定 $Z$ 的像，共 $6×4=24$ 个。每个 XY 基本脉冲的成本都记为一步（π 脉冲也是一步）。从单位门开始，依次尝试下面六种单步扩展。队列先进先出，因此首次到达某个旋转时得到最少步数。多条最短路径并列时，取按上述顺序最先找到的一条。这个顺序同时决定 Clifford 编号，换一套编号会改变同一个随机整数的物理含义。
        """,
    )
    code(
        "xy",
        """
        xy_basis = ("x90", "xm90", "y90", "ym90", "x180", "y180")
        cliffords, xy_words = [I3], [()]           # 编号 0 是单位门
        index_of = {tuple(I3.flat): 0}             # 9 个整数可作精确的字典键
        queue = deque([0])
        while queue:
            parent = queue.popleft()
            for gate in xy_basis:
                matrix = rotation[gate] @ cliffords[parent]
                key = tuple(matrix.flat)
                if key not in index_of:
                    index_of[key] = len(cliffords)
                    queue.append(index_of[key])
                    cliffords.append(matrix)
                    xy_words.append(xy_words[parent] + (gate,))
        assert len(cliffords) == 24
        """,
    )
    note(
        "xvz-note",
        r"""
        ### 3. 为相同的编号找 X＋virtual-Z 分解

        按播放顺序枚举 $Z(a),X(b),Z(c)$，三个角度各取 $0,+\pi/2,-\pi/2,\pi$。零角省略，一共有 64 种候选。按“物理 X 脉冲数、总指令数”排序，遇到同一旋转只取第一种。同成本的门串保留生成顺序，由此可以复现第 10 节采用的具体短表。例如编号 3 在 XY 中是 `y90`，在 XVZ 中依次是 `z90, xm90, zm90`。两者都只占用一只物理脉冲。下表逐行对齐全部编号，`I` 在播放时为空。
        """,
    )
    code(
        "xvz",
        """
        z_options = ((), ("z90",), ("zm90",), ("z180",))
        x_options = ((), ("x90",), ("xm90",), ("x180",))
        candidates = [a + b + c for a in z_options for b in x_options for c in z_options]

        def pulse_cost(word):
            return sum(g.startswith("x") for g in word), len(word)

        first_word = {}
        for word in sorted(candidates, key=pulse_cost):
            first_word.setdefault(tuple(word_rotation(word).flat), word)
        assert first_word.keys() == index_of.keys()
        xvz_words = [first_word[tuple(matrix.flat)] for matrix in cliffords]

        catalogue_table = pd.DataFrame({
            "编号": range(24),
            "XY（播放顺序）": [" ".join(w) or "I" for w in xy_words],
            "X＋virtual-Z（播放顺序）": [" ".join(w) or "I" for w in xvz_words],
            "XY 物理脉冲": [len(w) for w in xy_words],
            "XVZ 物理脉冲": [pulse_cost(w)[0] for w in xvz_words],
        }).set_index("编号")
        display(catalogue_table)
        """,
    )
    note(
        "sample-note",
        r"""
        ### 4. 抽取 Clifford，计算整串的一个逆，再展开播放顺序

        对每个深度 $m$ 和随机序列号 $s$，用 `[seed, m, s]` 建立独立的随机流，从 `0…23` 均匀、有放回地抽 $m$ 次。每个 shot 重放这串已冻结的编号。总旋转 $C=C_{m-1}\cdots C_1 C_0$ 是正交矩阵，可在目录里精确查到 $C^{-1}=C^T$。两种 basis 用同一个恢复编号。深度 $m$ 只计随机门。取 $m=0$ 时，随机串为空，恢复门为单位门，可测初态返回。默认 `seed=171, m=2, s=1` 的播放顺序是编号 10、18，然后是恢复门 2，满足 $C_2 C_{18} C_{10}=I$。
        """,
    )
    code(
        "sample",
        """
        # 独立运行使用教程默认值，同一内核内则沿用实验的 RB 设置。
        audit_depths = tuple(globals().get("RB_DEPTHS", (0, 1, 2, 4, 8, 16)))
        audit_sequences = globals().get("RB_SEQUENCES", 4)
        audit_seed = globals().get("RB_SEED", 171)
        draws = {}
        for m in audit_depths:
            for s in range(audit_sequences):
                rng = np.random.default_rng(np.random.SeedSequence([audit_seed, m, s]))
                indices = rng.integers(0, 24, size=m).tolist()
                total = I3
                for index in indices:
                    total = cliffords[index] @ total
                recovery = index_of[tuple(total.T.flat)]
                assert np.array_equal(cliffords[recovery] @ total, I3)
                draws[m, s] = (indices, recovery)

        # 默认查看一对不对易的 Clifford。可改为任一已采样的 (m, s)。
        example_key = (2, 1) if (2, 1) in draws else max(draws)
        sampled, inverse_id = draws[example_key]
        with_recovery = [*sampled, inverse_id]
        print("(m, s) =", example_key, "随机编号 =", sampled, "恢复编号 =", inverse_id)
        product = I3
        for step, index in enumerate(with_recovery):
            product = cliffords[index] @ product
            print("恢复" if step == len(sampled) else f"第 {step + 1} 门", index,
                  "XY", xy_words[index], "XVZ", xvz_words[index], "累计矩阵", product.tolist())
        """,
    )
    note(
        "frame-note",
        r"""
        ### 5. 从门名走到物理脉冲，再用完整的量子操作验算

        在共振旋转坐标系里，脉冲的旋转轴是 $\cos\phi\,X+\sin\phi\,Y$，旋转角由校准的 π/2 或 π 脉冲给出。负 X 的 $-\pi/2$ 转动可用正 $\pi/2$ 脉冲的时长和 $\phi=\pi$ 实现。一次逻辑 $R_z(\theta)$ 更新 RF 帧 $F\leftarrow F-\theta$，下一只物理脉冲的轴角为 $\phi_{\rm base}+F$。每条随机序列连同恢复门只在入口清一次 $F$。

        为什么用负号？设到某一步逻辑操作为 $U_{\rm log}=R_z(-F)U_{\rm phys}$。追加虚 Z 后，$R_z(\theta)R_z(-F)=R_z[-(F-\theta)]$，无需物理脉冲。追加相位为 $\phi$ 的逻辑脉冲时，由 $R_z(F)R_\phi(\beta)R_z(-F)=R_{\phi+F}(\beta)$ 得到上面的物理轴角。结束时乘回 $R_z(-F)$，才能检查包括末尾虚 Z 在内的完整操作。只看 $|0\rangle$ 是否回到亮态会漏掉纯 Z 错误。
        """,
    )
    code(
        "pulses",
        """
        Xp = np.array([[0, 1], [1, 0]])
        Yp = np.array([[0, -1j], [1j, 0]])
        Zp = np.diag([1, -1])
        I2 = np.eye(2, dtype=complex)
        half_pi = np.pi / 2
        phase0 = {"x90": 0, "xm90": np.pi, "x180": 0,
                  "y90": half_pi, "ym90": -half_pi, "y180": half_pi}
        z_angle = {"z90": half_pi, "zm90": -half_pi, "z180": np.pi}

        def unitary(axis, angle):
            return np.cos(angle / 2) * I2 - 1j * np.sin(angle / 2) * axis

        def play_on_paper(word):
            frame, physical = 0.0, I2
            trace = []
            for gate in word:
                if gate in z_angle:
                    frame -= z_angle[gate]
                    trace.append((gate, np.degrees(frame), None, None))
                else:
                    phi = phase0[gate] + frame
                    angle = np.pi if gate.endswith("180") else half_pi
                    axis = np.cos(phi) * Xp + np.sin(phi) * Yp
                    physical = unitary(axis, angle) @ physical
                    trace.append((gate, np.degrees(frame), np.degrees(phi) % 360, np.degrees(angle)))
            return unitary(Zp, -frame) @ physical, trace

        for basis_name, words in (("XY", xy_words), ("XVZ", xvz_words)):
            expanded = [g for index in with_recovery for g in words[index]]
            _, trace = play_on_paper(expanded)
            print(basis_name, "含恢复门的完整操作", expanded)
            display(pd.DataFrame(trace, columns=["门", "更新后帧角 / °", "物理脉冲轴角 / °", "转角 / °"]))
        """,
    )
    note(
        "checks-note",
        r"""
        对三根 Pauli 轴分别做一次检查。从二能级算出的酉矩阵 $U$ 重新计算 $R_{ij}=\mathrm{Tr}(\sigma_i U\sigma_j U^\dagger)/2$，与编号对应的整数矩阵比较。这会发现旋转方向、末尾帧或乘法顺序错误。接着把每条随机串展开到底，检查含恢复门的操作是否在全空间等于单位门（允许全局相位）。
        """,
    )
    code(
        "checks",
        """
        pauli_axes = (Xp, Yp, Zp)
        for basis_name, words in (("XY", xy_words), ("XVZ", xvz_words)):
            for index, word in enumerate(words):
                U, _ = play_on_paper(word)
                actual = np.array([[np.trace(a @ U @ b @ U.conj().T) / 2
                                    for b in pauli_axes] for a in pauli_axes])
                np.testing.assert_allclose(actual, cliffords[index], atol=1e-12, rtol=0)
            for indices, recovery in draws.values():
                expanded = [g for index in [*indices, recovery] for g in words[index]]
                U, _ = play_on_paper(expanded)
                np.testing.assert_allclose(abs(np.trace(U)) / 2, 1, atol=1e-12, rtol=0)
            print(basis_name, "通过 24 个 Clifford，以及", len(draws), "条含恢复门的完整序列")
        """,
    )
    note(
        "dsl-note",
        """
        ### 6. 核对编号、恢复门和实验的 DSL 指令

        同一内核运行过公共设置时，下一格逐项比较独立生成的门表、随机编号和恢复门，然后用刚算出的门串直接构造 DSL 指令。`section` 只在内存收集这些指令。实验第 9、10 节在对应扫描点的 `triggered_sequence` 中执行同样的 `reset_phase`、`shift_phase` 和 `play`。查看某个 Clifford 的独立推导可以直接改上面的 `example_key`。[项目的分解与发射代码](../../examples/artiq_spectrum/yb171_single_qubit_rb.py) · [项目的编号与随机抽样](../../src/taiyidsl/experiments/_single_qubit_clifford.py)
        """,
    )
    code(
        "dsl",
        """
        if "logical_circuits" in globals():
            from taiyidsl import section, shift_phase

            assert tuple(xy_words) == XY and tuple(xvz_words) == XVZ
            assert draws == {(c["depth"], c["sequence_id"]): (c["indices"], c["recovery"])
                             for c in logical_circuits}
            full_rf = Square(rf.pi_duration, amplitude=rf.pi_amplitude, frequency=rf.frequency)
            half_rf = Square(rf.pi2_duration, amplitude=rf.pi2_amplitude, frequency=rf.frequency)
            for basis_name, words in (("XY", xy_words), ("XVZ", xvz_words)):
                with section("audit_" + basis_name) as sample_section:
                    reset_phase(q0.drive_frame("rf"))
                    for index in with_recovery:
                        for gate in words[index]:
                            if gate in z_angle:
                                shift_phase(q0.drive_frame("rf"), -z_angle[gate])
                            else:
                                pulse = full_rf if gate.endswith("180") else half_rf
                                play(q0.rf, pulse, phase=phase0[gate])
                print(basis_name, [op.kind for op in sample_section.to_node().children])
        else:
            print("独立模式。运行前面的公共设置后，可在这一格核对实验使用的门表和随机序列。")
        """,
    )
    rb_statistics(cells)


def rb_statistics(cells):
    add_cell(
        cells,
        "markdown",
        "rb-appendix-counts-note",
        r"""
        ### 7. 从荧光计数到衰减曲线

        对一个扫描点 $(m,s)$，先累加同一序列的 shots 和格点。$N_{ms}$ 是两帧有效且 `pre` 亮的格点次数，$K_{ms}$ 是其中 `post` 仍亮的次数。已用参考态确认“亮 = 返回”时，序列返回率为 $K_{ms}/N_{ms}$。每个深度对这些**序列**等权平均。有的序列恰好装载较多，先把所有序列的 $K$ 和 $N$ 相加再相除会给它更大的权重。表中始终列计数得到的末图亮概率。只有亮支对应制备态时才可作为返回率。

        若第 9 或 10 节已分析过 `ARCHIVES` 中的归档，下面用该运行的 `shots.csv` 从逐发、逐格点分类重算。独立运行时可在 `audit_archives` 中提供同样的路径。两者都没指定时，用固定随机数模拟两个格点的二项计数，让本节可以完整运行。两种 basis 的模拟真值相同，示例中的差别来自抽样。
        """,
    )
    add_cell(
        cells,
        "code",
        "rb-appendix-counts",
        """
        import json
        from pathlib import Path

        audit_archives = globals().get("ARCHIVES", {})  # 或 {"rf_rb_xy": Path("..."), "rf_rb_xvz": Path("...")}
        rb_counts, fit_status = {}, {}
        for basis_name in ("XY", "XVZ"):
            name = "rf_rb_" + basis_name.lower()
            if name in audit_archives:
                folder = Path(audit_archives[name]) / "single_qubit_analysis"
                report = json.loads((folder / "fit.json").read_text(encoding="utf-8"))
                assert report["kind"] == "rb" and all(r["experiment"] == name for r in report["sources"])
                fit_status[basis_name] = report
                flags = ["pre_valid", "post_valid", "pre_loaded", "post_bright"]
                sites = pd.read_csv(folder / "shots.csv", dtype={flag: "boolean" for flag in flags})
                n = sites.pre_valid & sites.post_valid & sites.pre_loaded.fillna(False)
                k = n & sites.post_bright.fillna(False)
                rb_counts[basis_name] = sites.assign(N=n, K=k).groupby(["depth", "sequence_id"])[["N", "K"]].sum()
                print(basis_name, "归档", folder)

        if not rb_counts:
            count_rng = np.random.default_rng(2026)
            for basis_name in ("XY", "XVZ"):
                rows = []
                for m in (0, 1, 2, 4, 8, 16):
                    for s in range(4):
                        for site in ("s0", "s1"):
                            n = count_rng.integers(500, 1001)     # 模拟的有效初始装载数
                            k = count_rng.binomial(n, 0.47 * 0.94**m + 0.50)
                            rows.append((m, s, site, n, k))
                simulated = pd.DataFrame(rows, columns=["depth", "sequence_id", "site", "N", "K"])
                rb_counts[basis_name] = simulated.groupby(["depth", "sequence_id"])[["N", "K"]].sum()
            print("此处使用合成计数。两种 basis 都取 p=0.94。")

        for basis_name, counts in rb_counts.items():
            print(basis_name, "每条序列及各深度等权均值")
            probabilities = counts.K / counts.N.where(counts.N > 0)
            display(counts.assign(P_post_bright=probabilities), probabilities.groupby("depth").mean().rename("均值").to_frame())
        """,
    )
    add_cell(
        cells,
        "markdown",
        "rb-appendix-fit-note",
        r"""
        拟合 $P(m)=A p^m+B$，$A,B$ 自由。各深度平均值按其方差的倒数加权。每组先算序列间的方差，再算由有限装载数带来的方差下限，两者取大后除以序列数。试四个 $p$ 初值，取加权残差平方和最小的解。单比特退极化模型给出每 Clifford 的条件误差 $\mathrm{EPC}=(1-p)/2$。它针对这里的返回观测。俘获损失、串长相关的读出误差或明显的非指数衰减都会影响解释。

        区间通过每个深度内有放回地重抽随机序列得到。一次抽中某条序列便带上它的全部计数，重拟合 80 次，两端各取 2.5% 分位。下面保留实验分析的权重、初值、边界和重抽规则。读取归档时也显示正式分析的质量判定，无法分辨衰减时保留逐序列计数。[教程中的荧光计数与质量判定](../../examples/artiq_spectrum/yb171_single_qubit_analysis.py) · [RB 拟合和区间](../../src/taiyidsl/results/rb_analysis.py)
        """,
    )
    add_cell(
        cells,
        "code",
        "rb-appendix-fit",
        """
        import warnings
        from scipy.optimize import OptimizeWarning, curve_fit

        def decay(m, A, p, B):
            return A * p**m + B

        def fit_counts(lengths, blocks):
            means, errors = [], []
            for block in blocks:                       # 同一深度，一行是一条随机序列
                N, K = block.T
                prob = K / N
                means.append(prob.mean())
                shot_floor = np.maximum(prob * (1 - prob), 0.25 / N) / N
                errors.append(np.sqrt(max(prob.var(ddof=1), shot_floor.mean()) / len(prob)))
            means, errors = np.array(means), np.array(errors)
            if np.ptp(means) < 1e-8:
                return None
            best, best_score = None, np.inf
            for start_p in (0.5, 0.9, 0.98, 0.995):
                start = (max(0.05, means[0] - means[-1]), start_p, min(means[-1], 0.9))
                try:
                    with warnings.catch_warnings():
                        warnings.simplefilter("error", OptimizeWarning)
                        pars, cov = curve_fit(decay, lengths, means, p0=start, sigma=errors, absolute_sigma=True,
                                              bounds=([-1, 1e-8, 0], [1, 1, 1]), maxfev=20000)
                except (ValueError, RuntimeError, OptimizeWarning, FloatingPointError):
                    continue
                score = np.sum(((means - decay(lengths, *pars)) / errors)**2)
                if np.isfinite(cov).all() and score < best_score:
                    best, best_score = pars, score
            if best is None or abs(best[0]) < 1e-6 or not 1e-6 <= best[1] <= 1 - 1e-8:
                return None
            return best
        """,
    )
    add_cell(
        cells,
        "code",
        "rb-appendix-interval",
        """
        for basis_name, counts in rb_counts.items():
            report = fit_status.get(basis_name)
            if report and (not report["bright_is_return"] or report["status"] != "fit"):
                print(basis_name, "归档未确认返回率拟合", report.get("reason", report["status"]))
                continue
            grouped = list(counts.groupby("depth", sort=True))
            lengths = np.array([m for m, _ in grouped])
            blocks = [group[["N", "K"]].to_numpy(dtype=float) for _, group in grouped]
            pars = fit_counts(lengths, blocks)
            if pars is None:
                print(basis_name, "无法辨识衰减参数")
                continue
            A, p, B = pars
            print(basis_name, f"A={A:.4f}, p={p:.4f}, B={B:.4f}, 条件 EPC={(1-p)/2:.4f}")
            bootstrap_rng = np.random.default_rng(136)
            replicate_p = []
            for _ in range(80):
                sample = [block[bootstrap_rng.integers(len(block), size=len(block))] for block in blocks]
                fit = fit_counts(lengths, sample)
                if fit is not None:
                    replicate_p.append(fit[1])
            print("bootstrap 成功", len(replicate_p), "/ 80")
            if len(replicate_p) >= 64:
                quantiles = [0.025, 0.975]
                print("p 的 95% 区间", np.quantile(replicate_p, quantiles))
                print("条件 EPC 的 95% 区间", np.quantile((1 - np.array(replicate_p)) / 2, quantiles))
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
    rb_appendix(cells)
    notebook = nbformat.v4.new_notebook(cells=cells)
    notebook.metadata.kernelspec = dict(
        display_name="Python 3 (ipykernel)", language="python", name="python3"
    )
    notebook.metadata.language_info = dict(name="python", version="3.12")
    write_formatted_notebook(notebook, DESTINATION)


if __name__ == "__main__":
    main()
