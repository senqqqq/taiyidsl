"""Build the Chinese per-shot host callback tutorial."""

# Preserve the displayed notebook Markdown and code cells.
# ruff: noqa: E501
from pathlib import Path
from textwrap import dedent

import nbformat
from tutorial_notebook_format import write_formatted_notebook

OUTPUT = Path(__file__).resolve().parents[1] / "docs/tutorials/before_shot_zh.ipynb"


def main():
    cells = []
    md, code = nbformat.v4.new_markdown_cell, nbformat.v4.new_code_cell

    def add(kind, uid, text):
        cells.append(kind(dedent(text).strip(), id=uid))

    add(
        md,
        "intro",
        """
        # 用 `before_shot` 给每个扫描点执行 Python 任务

        扫描无量纲参数 $M=1,2,3$，做两轮 cyclic 平均。每次执行一个点，控制 PC 先调用 `before_shot(point, shot)`，随后启动该点的 ARTIQ kernel，返回后调用 `after_shot(point, shot)`。两轮共调用六次。下文用同一路 TTL 观察两种用途。

        1. PC 按当前 $M$ 给慢电源设置偏压，TTL 脉宽固定。
        2. PC 按当前 $M$ 计算脉宽，把结果作为参数传给 TTL kernel。

        **运行环境**　用 TaiyiDSL 项目 Python 内核执行 Run All。两个例子都运行实际导出的 host 和 kernel 源码，设备由离线驱动模拟。示例使用导出类的 `result_adapter` 接口；当前标准 `HardwareSession.run(compiled)` 在独立 worker 内创建自己的适配器，尚未开放从 Notebook 注入回调的入口。
        """,
    )
    add(
        code,
        "experiment",
        """
        import inspect
        import json
        import runpy
        from contextlib import contextmanager
        from pathlib import Path

        import numpy as np
        from taiyidsl import Experiment, Qubit, SweepParameter, reference_lab, trig, us

        q = Qubit("q0")
        lab = reference_lab([q])  # q.readout → ttl_0_readout；示例时基 1 mu = 1 ns
        M = SweepParameter("M", [1, 2, 3], unit="")
        roots = (Path.cwd(), *Path.cwd().parents)
        root = next((p for p in roots if (p / "src/taiyidsl").is_dir()), Path.cwd())
        out = root / "output" / "before_shot_demo"


        def marker_scan(q, scan, width, shots=2):
            exp = Experiment("marker_scan", [q])
            with exp.average(shots, mode="cyclic"), exp.sweep(scan), exp.realtime():
                trig(q.readout, width=width)
            return exp
        """,
    )
    add(
        md,
        "adapter-note",
        """
        ## 在哪个函数里写自己的任务？

        `point` 是从 0 开始的索引。用 `compiled.points[point].coordinates["M"]` 取当前数值。下面的适配器让两个示例共用同一对钩子。运行时打印的最后一列由模拟驱动实际收到的 TTL 两个边沿之差算出，可以用来核对回调是否改变了时序。
        """,
    )
    add(
        code,
        "adapter",
        """
        class ShotHooks:
            def __init__(self, compiled, my_python_task, clock):
                self.compiled = compiled
                self.my_python_task = my_python_task
                self.clock = clock

            def before_shot(self, point, shot):
                self.m = int(self.compiled.points[point].coordinates["M"])
                self.value = self.my_python_task(self.m)  # 每次 point/shot 都调用

            def after_shot(self, point, shot):
                rise, fall = self.clock.events[-2:]
                width_us = (fall["start_mu"] - rise["start_mu"]) / 1000
                print(f"{shot:>4} {point:>6} {self.m:>3} {self.value:>11g} {width_us:>10g}")

            def finish(self):
                pass
        """,
    )
    add(
        md,
        "fixture-intro",
        """
        下一格只负责在无仪器环境载入生成类。模拟时钟允许本例使用的整数微秒时间戳，`run()`、扫描循环及逐 shot 钩子均由导出源码执行。
        """,
    )
    add(
        code,
        "offline",
        """
        from taiyidsl.backends.artiq.mock_drivers import (
            _DriverClock, _fake_artiq, _MockCore, _MockSwitch,
        )


        @contextmanager
        def offline_ttl(export):
            clock = _DriverClock()
            clock.planned_times = range(0, 64_001, 1000)
            devices = {
                "core": _MockCore(clock),
                "ttl_0_readout": _MockSwitch(clock, "ttl_0_readout", "ttl_"),
            }
            with _fake_artiq(clock, devices):
                yield runpy.run_path(str(export["source"]))["GeneratedExperiment"], clock
        """,
    )
    add(
        md,
        "bias-intro",
        """
        ## 实验 A · 每个 shot 前设置外部慢电源

        令偏压为 `0.1 × M` V，随后发一个固定的 10 µs TTL。示例电源保存最近一次设定值；接入实验室驱动时，在 `my_python_task` 里设置并按仪器要求等待就绪。等待发生在 PC 上，回调返回到 TTL 上升沿的时间没有固定保证。
        """,
    )
    add(
        code,
        "bias-compile",
        """
        compiled_a = lab.compile(marker_scan(q, M, 10 * us))
        export_a = compiled_a.export_artiq(out / "bias")
        with offline_ttl(export_a) as (GeneratedA, clock):
            print(inspect.getsource(GeneratedA.run))
            print(inspect.getsource(GeneratedA._run_shot))
        """,
    )
    add(
        code,
        "bias-run",
        """
        class DemoSupply:
            def set_voltage(self, volts):
                self.setpoint_v = volts


        supply = DemoSupply()


        def my_python_task(m):
            supply.set_voltage(0.1 * m)
            return supply.setpoint_v  # 供日志显示，单位 V


        with offline_ttl(export_a) as (GeneratedA, clock):
            program = GeneratedA()
            program.build()
            program.result_adapter = ShotHooks(compiled_a, my_python_task, clock)
            print("shot  point   M  电源设定/V  TTL宽度/µs")
            program.run()
        """,
    )
    add(
        md,
        "width-intro",
        """
        ## 实验 B · 把当前扫描值变换成 TTL kernel 的输入

        目标为 $w(M)=(2+M^2)\\,\\mathrm{µs}$。先把 `M` 和名义脉宽 `nominal` 配对为一条扫描轴，使导出器生成**接受脉宽参数**的 TTL kernel。这里特意选 1、2、3 µs 为名义值，方便与运行时计算的 3、6、11 µs 区分。下面直接读取该次导出的参数表和 kernel 源码。
        """,
    )
    add(
        code,
        "width-compile",
        """
        nominal = SweepParameter("nominal", [1, 2, 3], unit="us")
        compiled_b = lab.compile(marker_scan(q, [M, nominal], nominal))
        export_b = compiled_b.export_artiq(out / "width")
        group, = json.loads(export_b["manifest"].read_text(encoding="utf-8"))["code_generation"]["groups"]
        print(group["kernel"], group["parameter_columns"])
        with offline_ttl(export_b) as (GeneratedB, clock):
            original = GeneratedB()
            original.build()
            print("编译时的三个 kernel 参数行 (mu):", [row.tolist() for row in original._point_values])
            print(inspect.getsource(GeneratedB._execute_point))
            print(inspect.getsource(GeneratedB.kernel_0))
        """,
    )
    add(
        md,
        "width-pass",
        """
        默认的 `_execute_point` 使用编译时的参数行。`_run_shot` 会忽略 `before_shot` 的返回值，所以适配器把计算结果保存在 `self.value`。下面只改 host 端的一处调用，把这个值换算为 mu，传给**刚才打印的同一个 kernel**。这一小段适配只适用于本例的单列 TTL 参数表。导出的 `compiled.json` 仍记录名义值。
        """,
    )
    add(
        code,
        "width-run",
        """
        def width_from_m(m):
            return 2 + m**2  # 本次的 my_python_task，返回整数 µs


        with offline_ttl(export_b) as (GeneratedB, clock):
            assert (group["kernel"], group["parameter_columns"]) == ("kernel_0", ["ttl_off_1_mu"])

            class RuntimeWidth(GeneratedB):
                def _execute_point(self, point):
                    width_mu = 1000 * self.result_adapter.value
                    self.kernel_0(np.array([width_mu], dtype=np.int64))

            program = RuntimeWidth()
            program.build()
            program.result_adapter = ShotHooks(compiled_b, width_from_m, clock)
            print("shot  point   M  回调宽度/µs  TTL宽度/µs")
            program.run()
        """,
    )
    add(
        md,
        "takeaway",
        """
        **怎么选。** 设置慢仪器时，实验 A 的标准回调就够了。若 $w(M)$ 只依赖预先知道的扫描坐标，日常实验更简单的做法是预计算一条配对轴，这样实际脉宽也进入编译记录。只有必须在 shot 开始前才能决定参数时，才需要实验 B 的运行时传参。多脉冲、DDS 或 AWG 的时序和资源约束须按各自的导出程序重新核对。

        **迁移到仪器。** 在拥有真实 ARTIQ 设备管理器的控制 PC 进程中构造导出类（B 使用子类），赋给 `program.result_adapter` 后调用 `program.run()`。真实 `EnvExperiment` 的构造会调用 `build()`；示例中的显式 `build()` 只用于模拟驱动。将电源操作接到真实驱动，将 `after_shot` 改成记录设定值或采集真实数据；示例的 `clock.events` 只提供模拟边沿。
        """,
    )
    add(
        code,
        "static-alternative",
        """
        widths = SweepParameter("width", [width_from_m(int(m)) for m in M.values], unit="us")
        fixed = lab.compile(marker_scan(q, [M, widths], widths))
        print("预计算后的 TTL 脉宽 (µs):", [p.logical_events[0].duration_mu / 1000 for p in fixed.points])
        """,
    )
    notebook = nbformat.v4.new_notebook(
        cells=cells,
        metadata={
            "kernelspec": {
                "display_name": "Python 3 (ipykernel)",
                "language": "python",
                "name": "python3",
            }
        },
    )
    write_formatted_notebook(notebook, OUTPUT)


if __name__ == "__main__":
    main()
