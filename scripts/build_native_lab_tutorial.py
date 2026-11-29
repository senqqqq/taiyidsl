"""Build the Chinese native preparation lesson from the reviewed ARTIQ sources."""

# Preserve the notebook's Markdown paragraphs, links and complete code cells.
# ruff: noqa: E501
from pathlib import Path
from textwrap import dedent

import nbformat
from tutorial_notebook_format import write_formatted_notebook

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs/tutorials/native_mot_clock_zh.ipynb"
UPSTREAM = "https://github.com/TaiyiQ/atom-control/blob/e2eedceeae6408bfb1c8f6aa7c4da3dfc4184d2e/artiq-master"
ENTRIES = f"{UPSTREAM}/repository/20261120"


def main():
    cells = []

    def add(kind, uid, source):
        cells.append(kind(dedent(source).strip(), id=uid))

    md, code = nbformat.v4.new_markdown_cell, nbformat.v4.new_code_cell
    add(
        md,
        "one-shot",
        """
        # 把原生 ARTIQ 原子制备接到 Spectrum 门序列前

        **每个 shot：Green MOT → GM 冷却 → 556 nm 光抽运 → Kasli 发 TTL、Spectrum 播放探测脉冲 → 399 nm 三帧触发和复位。**
        做两次 shot，只把 MOT 压缩时间从 100 ms 改为 120 ms。示波器上两次应看到相同的探测波形。

        在控制 PC 上打开项目 Python 3.12 内核。准备好实验室的 [atom-control 源码](https://github.com/TaiyiQ/atom-control/tree/production/artiq-master/repository/20261120)，把下格的 `ATOM_MASTER` 指向含 `lib/` 和 `device_db.py` 的目录。
        若在新机器上从零准备，可在 TaiyiDSL 项目根目录执行 `git clone --branch production https://github.com/TaiyiQ/atom-control.git output/native_lab_sources`，这正是下格的默认位置。**Run All 默认只用本地源码编译和导出。**
        """,
    )
    add(
        code,
        "source-and-device-inputs",
        """
        import json
        import os
        import runpy
        from pathlib import Path

        from taiyidsl import (
            DeviceSetup, Experiment, LabConfig, MHz, NativeModule, NativeProgram,
            NativeStage, Qubit, Square, SweepParameter, delay, kHz, play, us,
        )

        ROOT = next(p for p in (Path.cwd(), *Path.cwd().parents) if (p / "src/taiyidsl").is_dir())
        ATOM_MASTER = Path(os.environ.get("TAIYI_ATOM_MASTER", ROOT / "output/native_lab_sources/artiq-master"))
        DEVICE_DB = ATOM_MASTER / "device_db.py"  # 可改为控制 PC 当前使用的可信设备库
        SERIAL = "OFFLINE"  # 上机时填写 /dev/spcm0 的铭牌序列号
        ARTIQ_PYTHON = os.environ.get("TAIYIDSL_ARTIQ_PYTHON") or str(
            ROOT / "local_config/hardware-worker/bin/taiyidsl-artiq-python"
        )
        OUT = ROOT / "output/native_lab_tutorial/mot_sweep"
        if not (ATOM_MASTER / "lib/_GreenMOTbase.py").is_file():
            raise FileNotFoundError(f"请将 ATOM_MASTER 指向实验室的 artiq-master 目录，当前为 {ATOM_MASTER}")
        """,
    )
    add(
        md,
        "wiring",
        """
        ## 1　沿用已验证的一路接线

        取双卡教程中的第一路：**Kasli `ttl20` → `/dev/spcm0` 的 EXT0；CH0 → 示波器**。用原设备库解析 MOT 的 DDS、Zotino 和快门。只给 DSL 新增一路逻辑信号 `q.clock`。先在示波器上看 200 kHz 电波形；要驱动 578 nm 光路，再换成实测 RF/IF 频率、幅度和接线。[双 TTL 接线示例](artiq_spectrum_dual_ttl_clock_zh.ipynb)
        """,
    )
    add(
        code,
        "setup",
        """
        db = runpy.run_path(str(DEVICE_DB))["device_db"]  # 执行可信配置，取得原生驱动使用的设备声明
        spec_db = {"spcm0": {
            "address": "/dev/spcm0", "serial_number": SERIAL, "active_channels": [0],
            "output_range_mv": 500, "clock_policy": "internal_pll_bench",
            "trigger_latency_samples": 64,
        }}
        descriptor = {
            "backend": "artiq_spectrum",
            "instruments": {
                "core": {"kind": "artiq", "device": "core"},
                "spcm0": {"kind": "spectrum", "device": "spcm0"},
            },
            "channels": {"probe": {"instrument": "spcm0", "channel": 0}},
            "signals": {"q": {"clock": "probe"}},
            "sync_groups": {"clock_awg": {
                "cards": ["spcm0"], "trigger": "ttl20", "output_basis": "setpoints_only",
            }},
        }
        setup = DeviceSetup.from_descriptor(descriptor, device_db=db, spec_db=spec_db)
        q = Qubit("q", signals={"clock": "q.clock"})
        lab = LabConfig(setup, qubits=[q], artiq_python=ARTIQ_PYTHON, emulation=not SERIAL.isdecimal())
        """,
    )
    add(
        md,
        "source-map",
        f"""
        ## 2　从原实验选出一次 shot 需要的代码

        **注册只选类和方法，原文件中的语句不会自动删改或重排。** 实际导入的实验室模块是 `lib._GreenMOTbase`。GM 和光抽运原本写在独立实验的循环中，所以我们把这两段原句整理成具名 kernel，放在继承该基类的 [AtomPreparation](../../examples/artiq_spectrum/atom_preparation.py) 里。扫描和重复由下文的 DSL 实验统一安排。

        | 来源 | 一次 shot 保留什么 | 原实验的其余步骤如何处理 |
        |---|---|---|
        | [GreenMOT.run]({ENTRIES}/GreenMOT.py#L35-L49) 和 [基类]({UPSTREAM}/lib/_GreenMOTbase.py#L478-L517) | `load_mot(compression_s)` 保留恢复调度余量、等 5 ms 和原样调用 `prepare_GreenMOT()`，装载、压缩、关场仍按基类执行。 | 去掉打印和外层扫描。原入口循环里的 `scan_index` 只打印；本例另选真正控制压缩的 `T_compress`。成像与复位移到 shot 末尾。 |
        | [GrayMolasses.py · StatePrep.run]({ENTRIES}/GrayMolasses.py#L52-L76) | 第 60–68 行单独成为 `gray_molasses(frequency_hz)`：设置 556 DDS、加偏置、稳场 0.1 ms、照光 4 ms、关光和快门、恢复偏置、再等 0.1 ms。 | 原双循环中的 `GM_preparation_freq` 变成方法形参。这里跳过重复装载、TOF 和成像。 |
        | [Stateprepartion_Spectrum.py · StatePrepSpectrum]({ENTRIES}/Stateprepartion_Spectrum.py#L208-L231) | 第 209–217 行成为 `optical_pump(frequency_hz, attenuation_db)`。沿用 1 ms 稳场、10 µs 等待、1 ms 光抽运和 10 µs 消光；原属性 `f_preparation`、`att_preparation` 改由调用处传入。 | 只取抽运；略去原 RF 触发、blow-away 和上位机控卡。抽运后偏置保持到探测结束。 |
        | [Stateprepartion.py · StatePrep._shot]({ENTRIES}/Stateprepartion.py#L170-L193) | 第 187–193 行成为 `read_and_restore()`：等 TOF、恢复偏置、设置 399 DDS、三帧成像触发、调用基类 `initialization()` 收尾。 | 一次 shot 只收尾一次。这里用 DSL 的 AWG 脉冲取代原 578 DDS 门，省去原钟谱的 OFF/ON 成对装载。 |

        [原设备初始化]({UPSTREAM}/lib/_GreenMOTbase.py#L60-L91) 的首句 `core.reset()` 交给生成的顶层实验；组件用 `break_realtime()` 开始，保留后续 DDS、Zotino 初始化顺序，并在第一发前关闭 556 探测 RF 开关、把下降沿触发的相机 TTL 置高。继承的 `build()` 继续绑定设备并读取原参数默认值，仅略过这些方法用不到的 master 虚拟设备 `scheduler`，以便控制 PC 直连。
        """,
    )
    add(
        md,
        "registration",
        """
        ## 3　把 ARTIQ 方法注册成 DSL 调用

        `NativeModule.from_package` 选中一个类。这里 `root` 指向教程提供的阶段文件，`source_overrides` 指向实验室已有的基类，两者在 ARTIQ worker 中一起导入。`resources` 列出组件占用的设备，AWG 触发线由 DSL 单独控制。
        `build_kwargs` 的三个数直接传给 `AtomPreparation.build(gm_offset_v, pump_offset_v, tof_s)`，整次运行固定。偏置单位为 V，TOF 单位为 s；其余基类参数沿用源码默认值，上机前请对照该次实验的设定。

        一个 shot 的顺序是 **prefix → timed → DSL 控制 → suffix**，可省去没有用到的阶段。`timed` 和 `suffix` 都要声明并核对准确时长。本例把三个可变长准备入口都注册为 `prefix`。读出和复位含阻塞等待，由 `after_shot` 在控制段结束后调用。
        """,
    )
    add(
        code,
        "native-module",
        """
        preparation = NativeModule.from_package(
            root=ROOT / "examples/artiq_spectrum",
            entry="atom_preparation:AtomPreparation",
            source_overrides={
                "lib": ATOM_MASTER / "lib/__init__.py",
                "lib._GreenMOTbase": ATOM_MASTER / "lib/_GreenMOTbase.py",
            },
            resources=(
                "AOM_556_Lock AOM_399_Push AOM_578_Shift AOM_399_Probe AOM_759_Switch "
                "AOM_399_3DMOT AOM_399_2DMOT AOM_556_pump AOM_399_zeeman "
                "AOM_556_Probe AOM_556_3DMOT AOM_556_Raman zotino0 led2 "
                "ttl_MindVision_Cam ttl_Camera_Trig ttl_399_Probe_Sh ttl_399_Push_Sh "
                "ttl_399_3DMOT_Sh ttl_556_3DMOT_Sh ttl_556_Probe_Sh"
            ).split(),
            build_kwargs={"gm_offset_v": 2.475, "pump_offset_v": 3.0, "tof_s": 0.002},
            initialize="initialize_preparation",
            after_shot="read_and_restore",
        )
        """,
    )
    add(
        code,
        "native-program",
        """
        native = NativeProgram(
            modules={"atoms": preparation},
            stages={
                # DSL 调用名 → (组件实例名, 该类的 @kernel 方法名, 时间边界)
                "mot": NativeStage("atoms", "load_mot", timing="prefix"),
                "gm": NativeStage("atoms", "gray_molasses", timing="prefix"),
                "pump": NativeStage("atoms", "optical_pump", timing="prefix"),
            },
        )
        """,
    )
    add(
        md,
        "sweep-binding",
        f"""
        ## 4　扫原生 MOT 的压缩时长，门脉冲保持固定

        **`native.mot(compression_s=...)` 的参数名直接来自 `load_mot(self, compression_s)`**，调用时省略 `self`。原方法 `prepare_GreenMOT(self)` 没有时长形参。适配入口在调用它之前多做了一次赋值：

        ```python
        @kernel
        def load_mot(self, compression_s):
            self.T_compress = compression_s
            self.core.break_realtime()
            delay(5 * ms)
            self.prepare_GreenMOT()
        ```

        基类通过 `setattr_argument` 把 `T_compress` 标记为 kernel 常量。适配类在 `build()` 中用 `self.kernel_invariants.discard("T_compress")` 允许逐 shot 写入。原压缩方法仍按 `self.T_compress / 80` 定每段时长。把扫描轴传给 **stage 的形参**，`build_kwargs` 只接收固定配置。原参数范围为 20–1000 ms，本例选 100、120 ms，编译器分别传入 `0.100`、`0.120` 秒。[原参数声明]({UPSTREAM}/lib/_GreenMOTbase.py#L47) · [原压缩方法]({UPSTREAM}/lib/_GreenMOTbase.py#L139-L157)

        下一格就是整个实验。**调用顺序由 `realtime()` 里的三行决定。** `prefix` 允许准备过程中恢复 RTIO 余量。最后一个 prefix 返回后才建立门序列的时间原点。`delay(10 * us)` 从 AWG 序列的逻辑起点计时，抽运关光到实际出波的间隔需实测。
        """,
    )
    add(
        code,
        "one-experiment",
        """
        compression = SweepParameter("compression", [100, 120], "ms")
        probe = Square(50 * us, amplitude=0.2, frequency=200 * kHz)

        exp = Experiment("mot_compression_then_clock_probe", [q])
        with exp.average(1), exp.sweep(compression), exp.realtime():
            native.mot(compression_s=compression)
            native.gm(frequency_hz=105.4 * MHz)
            native.pump(frequency_hz=106.1 * MHz, attenuation_db=27.5)
            with exp.triggered_sequence(group="clock_awg"):
                delay(10 * us)
                play(q.clock, probe)
            # 门序列结束后，after_shot 调用一次 read_and_restore()。
        """,
    )
    add(
        md,
        "inspect",
        """
        ## 5　看编译器实际交给每个点的参数

        每点一个顶层 ARTIQ kernel，串起原生准备、`ttl20` 触发和读出。运行下格应看到 `load_mot` 的实参分别为 `[0.1]`、`[0.12]`，GM 与抽运实参相同。打开打印出的文件，找到 `point_0` 或 `point_1`，就能按调用顺序对照。

        若改扫 GM 频率，可把唯一的轴换成 `gm_freq = SweepParameter("gm_freq", [105.3, 105.4], "MHz")`，在 `exp.sweep(gm_freq)` 内固定 `native.mot(compression_s=0.100)`，调用 `native.gm(frequency_hz=gm_freq)`。该方法已经接收 Hz 形参，可以直接使用。
        """,
    )
    add(
        code,
        "compile-and-inspect",
        """
        compiled = lab.compile(exp)
        export = OUT / "export"
        compiled.export(export)
        plan = json.loads((export / "artiq/manifest.json").read_text(encoding="utf-8"))
        for point in plan["native_composition"]["points"]:
            print(f"point_{point['index']}", [(s["component_method"], s["args"]) for s in point["prefix"]])
        print(export / "artiq/experiment.py")
        """,
    )
    add(
        md,
        "hardware",
        f"""
        ## 6　控制 PC 上执行

        填好 `DEVICE_DB`、卡序列号和 ARTIQ worker 路径。worker 需要能读取上述源码，并装有基类导入的 `tifffile`（Nix worker 的 Python 包列表可加入 `ps.tifffile` 后重新构建）。沿用双 TTL 台架的内部 PLL（1.25 GS/s），确认 `ttl20` 专供 EXT0、与相机触发分开。

        用现场标定填写偏置。按此版基类对 EW 驱动标注的 6 V/A、0.5 A 上限，源码默认的抽运设定 `0.3 + 3.0 V` 折合 0.55 A，已超过该标注。若使用这款驱动，先将 `pump_offset_v` 换为实验台核定值，再重新编译。首次只打一发可将扫描列表改为 `[100]`。[EW 驱动与基准偏置]({UPSTREAM}/lib/_GreenMOTbase.py#L49-L50)

        连接先读回设备身份；执行时上传波形、等卡就绪，再按扫描顺序触发。一次正常运行中，组件初始化一次，每一发都重新装载并在探测后发出三次相机触发。回执记录完成的 shot，图像由实验室采集端接收。[控制 PC 的 worker 设置](../nix_hardware_worker.md)
        """,
    )
    add(
        code,
        "explicit-run",
        """
        RUN_EXPERIMENT = False
        if RUN_EXPERIMENT:
            with lab.connect() as session:
                print(session.observed)
                receipt = session.run(compiled)
            print(receipt["completed_shots"])
        """,
    )
    add(
        md,
        "single-class-api",
        """
        **已有单个原生类时怎么选？** 本例用 `NativeProgram` 给三个方法起 DSL 名字，同一实例上的准备和读出能共用偏置与设备。其他独立组件也可加入 `modules`，共享设备时需声明参与者和初始化归属。对于只需 `build(self)` 的单类，`pkg = NativeKernelPackage.from_package(...)` 配合 `pkg.kernel("方法名", timing="prefix")` 可直接取得按位置传参的 DSL 调用。它的 `finalize_method` 每 shot 执行；在本例的模块接口中，`after_shot` 每 shot 执行，`finalize` 在会话结束时执行。[原生组件接口](../native_components.md)
        """,
    )
    notebook = nbformat.v4.new_notebook(
        cells=cells,
        metadata={
            "kernelspec": {
                "display_name": "Python 3 (TaiyiDSL)",
                "language": "python",
                "name": "python3",
            }
        },
    )
    write_formatted_notebook(notebook, OUTPUT)


if __name__ == "__main__":
    main()
