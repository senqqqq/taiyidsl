"""Build the Chinese tutorial for deferred Python calls in a public session."""

from pathlib import Path
from textwrap import dedent

import nbformat
from tutorial_notebook_format import write_formatted_notebook

OUTPUT = Path(__file__).resolve().parents[1] / "docs/tutorials/exp_call_zh.ipynb"


def main():
    cells = []

    def markdown(uid, source):
        cells.append(nbformat.v4.new_markdown_cell(dedent(source).strip(), id=uid))

    def code(uid, source):
        cells.append(nbformat.v4.new_code_cell(dedent(source).strip(), id=uid))

    markdown(
        "intro",
        """
        # 在扫描过程中调用 Python 函数

        在两个偏压下各扫三个 TTL 脉宽，每个点做两次。电源在每次正式运行时开一次输出，
        进入一个偏压段时设置电压，每个 shot 开始前记录当时的偏压和脉宽。
        本例用内存电源和离线 worker，可以直接 Run All。
        """,
    )
    code(
        "checkout",
        """
        import sys
        from pathlib import Path

        root = next(p for p in (Path.cwd(), *Path.cwd().parents)
                    if (p / "examples/host_call_demo.py").is_file())
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        """,
    )
    code(
        "setup",
        """
        import json
        import math
        import time
        from collections import Counter
        from itertools import islice

        from examples.host_call_demo import demo_lab, demo_session
        from taiyidsl import Experiment, Qubit, SweepParameter, trig

        lab = demo_lab()
        q = Qubit("q0")
        """,
    )
    markdown(
        "authoring",
        """
        ## 定义慢仪器和实验

        扫描轴 X 用无量纲数值存 mV，设置电源时换算成 V。时间轴 T 声明为 µs，
        回调收到的是秒。传给 `exp.call` 的第一个参数是函数或绑定方法。
        Python 会立即求值，所以要写 `exp.call(supply.enable_output)`。
        """,
    )
    code(
        "experiment",
        """
        class DemoSupply:
            def __init__(self):
                self.events = []

            def enable_output(self):
                self.events.append(("enable",))

            def set_bias_volts(self, volts):
                time.sleep(0.3)  # 模拟电源稳定，便于观察 cell 中的回调阶段。
                self.events.append(("bias_V", volts))


        def bias_scan(q, supply, bias, duration, shots, mode, on_shot):
            def set_bias(millivolts):
                supply.set_bias_volts(millivolts * 1e-3)
                # 若驱动发命令后立即返回，在这里等待电源稳定。

            exp = Experiment("bias_vs_duration", [q])
            exp.call(supply.enable_output)
            with exp.average(shots, mode=mode):
                with exp.sweep(bias):
                    exp.call(set_bias, bias)
                    with exp.sweep(duration):
                        exp.call(on_shot, bias, duration)
                        with exp.realtime():
                            trig(q.readout, width=duration)
            return exp


        supply = DemoSupply()


        def record_shot(bias_mV, duration_s):
            supply.events.append(("shot", bias_mV, duration_s))


        X = SweepParameter("bias_mV", [10, 20], unit="dimensionless")
        T = SweepParameter("duration", [1, 2, 3], unit="us")
        mode = "cyclic"  # 改成 "sequential" 可比较同一点连续做两个 shot 的顺序
        exp = bias_scan(q, supply, X, T, 2, mode, record_shot)
        assert supply.events == []
        """,
    )
    markdown(
        "preview-intro",
        """
        ## 编译、预览和导出

        前五行预览给出了开输出、设置第一个偏压，以及该偏压下各 shot 的实参。
        每行标出 point 和 shot 索引。导出物保存调用计划，Python 函数留在本进程。
        """,
    )
    code(
        "preview",
        """
        compiled = lab.compile(exp)
        estimate = compiled.estimate_duration()
        assert estimate["total_shots"] == 12
        assert math.isclose(estimate["known_hardware_s"], 24e-6)
        for call in islice(compiled.preview_host_calls(), 5):
            print(call["scope"], call["point"], call["shot"],
                  call["name"], call["args"])

        export = compiled.export(root / "output/host_call_demo/preview")
        print("导出的 host 程序", export["source"])
        print("已执行的电源操作", supply.events)
        assert supply.events == []
        """,
    )
    markdown(
        "run-intro",
        """
        ## 执行并核对顺序

        演示 worker 用假设备记录 kernel 提交。连接完成时电源记录仍为空。
        调用正式的 `session.run(compiled)` 后，worker 在相应边界等待本进程的函数返回。
        观察当前 cell 的进度条。设定偏压后模拟电源会等待 0.3 秒，此时
        已完成数保持不变。时间轴合计 24 µs，实际运行还包括这些等待。
        日志中 `bias_V` 的单位为 V，`shot` 的两个读数分别为 mV 和秒。
        """,
    )
    code(
        "run",
        """
        with demo_session(lab) as session:
            assert supply.events == []
            receipt = session.run(compiled)
            (saved_path,) = session.directory.glob("run_*/execution_receipt.json")

        saved = json.loads(saved_path.read_text(encoding="utf-8"))
        assert saved["completed_shots"] == receipt["completed_shots"]
        assert saved["timing"]["completed_shots"] == 12
        for event in supply.events:
            print(*event)
        counts = Counter(event[0] for event in supply.events)
        bias_changes = 4 if mode == "cyclic" else 2
        assert counts == {"enable": 1, "bias_V": bias_changes, "shot": 12}
        assert len(receipt["completed_shots"]) == counts["shot"]
        print("各操作次数", dict(counts))
        """,
    )
    markdown(
        "failed-bias",
        """
        ## 偏压未稳定时，停在哪个点？

        下面故意让模拟电源在首次切换到 20 mV 时抛错。使用 cyclic 平均，
        前三个 shot 已经完成。进度条应停在 25%，标出第四个点和失败的回调。
        """,
    )
    code(
        "failed-run",
        """
        class UnsettledSupply(DemoSupply):
            def set_bias_volts(self, volts):
                if volts == 0.020:
                    raise RuntimeError("20 mV 未稳定")
                super().set_bias_volts(volts)


        broken = UnsettledSupply()
        failing = lab.compile(bias_scan(q, broken, X, T, 2, "cyclic", print))
        with demo_session(lab) as session:
            try:
                session.run(failing)
            except RuntimeError as error:
                assert str(error) == "20 mV 未稳定"
            (failed_path,) = session.directory.glob("run_*/execution_receipt.json")
        partial = json.loads(failed_path.read_text(encoding="utf-8"))
        assert partial["status"] == "failed"
        assert partial["completed_shots"] == [
            {"point": point, "shot": 0} for point in range(3)
        ]
        assert partial["timing"]["completed_shots"] == 3
        print("回执确认完成", partial["completed_shots"])
        """,
    )
    markdown(
        "lab",
        """
        cyclic 做完六个点再开始第二轮，因此每个偏压要设两次。sequential 在每个点连续做
        两个 shot，每个偏压只需设一次。同一个 session 再次运行，电源会重新开一次输出。

        ## 换成实验室配置

        用已连接的电源、实验室的通道和自己的记录函数重新构建实验。
        在 notebook 重启后，重新运行定义和编译单元可恢复函数绑定。
        以下代码展示实验室中的用法。

        ```python
        exp = bias_scan(q, source, X, T, 2, mode, log_shot)
        compiled = lab.compile(exp)
        with lab.connect() as session:
            receipt = session.run(compiled)
        ```
        """,
    )
    notebook = nbformat.v4.new_notebook(
        cells=cells,
        metadata={
            "kernelspec": {
                "display_name": "Python 3",
                "language": "python",
                "name": "python3",
            }
        },
    )
    write_formatted_notebook(notebook, OUTPUT)


if __name__ == "__main__":
    main()
