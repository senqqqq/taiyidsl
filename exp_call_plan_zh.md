# TaiyiDSL 实施计划 · 在实验中注册运行时 Python 调用

**目标**　在实验定义里写一行 `exp.call(fn, *args, **kwargs)`，在正式的 `session.run(compiled)` 中按它所在的 host 循环层级执行。首版交付例 A，即运行用户的同步 Python 函数设置慢仪器。例 B 需要把运行时计算值送入已编译时序，单独设计。

## 1. 从实验作者的写法确定语义

下面是拟议 API。假定 `lab`、`q` 和外部慢仪器 `source` 已配置，示例的 `source.set_bias_volts` 会等待偏压稳定。如果实际驱动只负责发送命令，就在自己的 `set_bias` 函数中补上等待。

```python
X = SweepParameter("bias_mV", [10, 20], unit="dimensionless")
T = SweepParameter("duration", [1, 2, 3], unit="us")
exp = Experiment("bias_vs_duration", [q])


def set_bias(bias_mV):
    source.set_bias_volts(bias_mV * 1e-3)


exp.call(source.enable_output)
with exp.average(2, mode="cyclic"):
    with exp.sweep(X):
        exp.call(set_bias, X)
        with exp.sweep(T):
            exp.call(print, "shot", X, T)
            with exp.realtime():
                play(q.raman, Square(T))

compiled = lab.compile(exp)
with lab.connect() as session:
    session.run(compiled)
```

这里用无量纲轴存偏压的 mV 读数，由 `set_bias` 显式转成 V。对于 DSL 原生支持的单位，回调接收和编译点坐标一致的数值。例如 `T` 的第一个实参是 `1e-6` 秒。传给 `exp.call` 的是函数对象；直接写 `set_bias(...)` 仍遵循 Python 立即求值规则。

| 注册位置 | 运行边界 | 本例 global cyclic | 换成 global sequential |
|---|---|---:|---:|
| 根部，`average` 前 | 每次正式 run 开头 | 1 | 1 |
| `sweep(X)` 内，`sweep(T)` 前 | 每次进入一个外层 X 索引对应的扫描段 | 4 | 2 |
| `sweep(T)` 内，`realtime()` 前 | 每个实际执行的 (point, shot) | 12 | 12 |

默认 cyclic 的可观测顺序为：开输出；设 10 mV，做三个 T；设 20 mV，做三个 T；第二轮再按 10、20 mV 各做三个 T。sequential 下，设 10 mV 后依次在每个 T 做两个 shot，再设 20 mV 并重复。再次调用同一个 session 的 `run(compiled)` 会从开输出重新开始。

同层多个 call 按书写顺序同步执行。根部只能用常量，进入 X 后可以用 X，进入 T 后可以用 X 和 T。支持同层配对扫描的各个参数。首版支持根部前缀、进入下一层 host sweep 前的前缀，以及 shot 时序前缀。若没有 sweep，写在 average 内且紧接时序前的 call 每个 shot 执行。写进 realtime 或写在子 sweep／时序之后，首版在构建或编译时指出具体位置。回调结果不参与脉冲编译。

## 2. 实施步骤

| 步骤 | 修改位置 | 可验收的结果 |
|---|---|---|
| 1. 增加 DSL 入口 | `dsl/experiment.py`、源树节点 | `exp.call` 记录调用位置、参数、关键字参数和源位置。函数或绑定方法留在所属 Experiment 的内存绑定表中。两个位置即使引用同一个函数也各自保留，构建器撤销失败的 block 时同步清理绑定。 |
| 2. 编译 host 调用计划 | `compiler/preparation.py`、`compiler/artifact.py` | 扩展“一个 average + 一条嵌套 sweep 链”的解析。先提取合法层级的 call，再对时序树进行原有的后端、资源及参数检查。用结构化的调用编号、作用域、顺序和实参描述生成可序列化的计划，并纳入完整性检查。常量实参在编译时取快照，扫描实参保留参数引用，到执行时取当前值。编译对象持有函数绑定的浅快照，避免复制仪器句柄。 |
| 3. 接入实际执行顺序 | `host_plan.py`、`compiler/chunking.py`、ARTIQ 导出的 host 循环 | 复用现有的 point/shot 遍历顺序与 `CompiledPoint.axis_indices`，按需产生 run 开头、进入扫描段和执行 shot 前的事件。同一套边界规则供运行及离线预览使用，避免在编译体中铺开 shots × points 份调用。point kernel 保留原有输入及时序。 |
| 4. 接通正式 session | `runtime/session.py`、`worker_entry.py`、`worker.py`，以及 ARTIQ 和混合后端的 host 入口 | worker 在执行边界发出请求，发起 `session.run` 的 Python 进程按调用编号执行已绑定函数并回传成功或异常。worker 收到成功后才继续。这样 notebook 函数、闭包和已经连接的外部仪器可以直接使用。没有 call 的实验沿用原有通信路径。 |
| 5. 更新预览、示例与测试 | `compiled` 的导出和预览、现有 worker 测试替身、中文教程 | 可查看调用层级、参数引用和顺序。导出过程可能运行生成的 host 代码来验证顺序，该过程只记录预期事件。交付一个短 notebook，用记录调用的假仪器演示三个位置，再展示正式 session 的相同用法。 |

实现时以仓库的 `src/taiyidsl/` 为上表模块路径的起点。当前编译准备阶段检查根部只有一个 average，只沿单一子节点解析嵌套 sweep。只给现有 `before_shot` 加一个函数，无法表达前两个位置。已有 `result_adapter.before_shot` 继续负责探测器生命周期，实验作者无需配置它来使用 `exp.call`。

### 时序和分块的约定

- 根部 call 放在 run 的绑定、配置和可提前完成的目标检查之后，放在本次 run 的 `initialize_devices()` 之前。`lab.connect()` 有独立的连接与探测过程。
- 对同一个 shot，先完成新进入的外层 call，再完成该 shot 的 call，之后才进入已有 detector 准备、Spectrum arm 和 point kernel 路径。前一 shot 的完成处理结束后才开始下一 shot 的 call。慢操作只影响 shot 间的墙钟时间。
- 进入扫描段按轴的**索引前缀**判断。因此 X 取值 `[10, 10]` 仍是两个位置。cyclic 的每轮扫描都重新进入各层，即使 X 只有一个值。sequential 在同一完整点重复 shot 时只重做 shot 级调用。
- `scope="global"` 下切换上传块不重新触发外层调用。`scope="chunk"` 按每个逻辑 chunk 单独做平均，每个 chunk 开始时重新进入当前轴前缀；即使切块时 X 相同，也会重新设置 X。根部 call 两种情况下始终每 run 一次。写在 average 内、第一层 sweep 前的 call 对应空的轴前缀，即 cyclic 每个扫描轮次一次，sequential 每个逻辑平均批次一次。

### 导出和失败行为

- 导出物保存调用计划与函数显示名。调用函数的实际 Python 对象保留在发起 run 的进程。首版在 notebook 重启后重新运行定义和编译单元即可恢复绑定。只拿到磁盘产物时仍可检查计划，执行缺失绑定的产物要在调用仪器前给出具体的缺失位置。
- 请求与应答携带 run 和本次调用标识。函数抛错立即中断后续扫描，保留原始错误、调用位置和已完成的 point/shot。失败发生在某个 shot 的准备阶段时，该 shot 不发触发。应答中断时，已发出的仪器命令可能生效，不自动重发。
- 首先验收普通编译的 ARTIQ 和 ARTIQ＋Spectrum 两条 `session.run(compiled)` 路径。独立 Spectrum session 可复用相同计划在本进程直接调函数。流式执行另有恢复和重放语义，待单独接入。尚未接入的执行入口遇到带 call 的实验要提前报告，不可跳过 call 后继续执行。

## 3. 验收清单

1. **正式入口**　用现有 worker 替身，从 `lab.compile(exp)` 经导出、预览、连接到 `session.run(compiled)` 跑完整路径。断言定义、编译、预览、导出和连接期间计数均为零，正式 run 才产生第一条用户调用。
2. **次数与顺序**　逐条比对上例两种平均模式的轨迹，同时断言三项计数分别为 `1/4/12` 和 `1/2/12`。同一 session 连跑两次，根部调用累计两次。覆盖同层多次注册同一函数、单值轴、重复轴值、配对轴、无 sweep 和两种分块作用域。
3. **绑定与时序**　验证慢仪器对象确实属于发起 run 的进程；X 层引用内层 T 报错；`us` 在回调中得到秒。根部调用先于 run 初始化，最内层调用先于对应 shot 的 arm 和 trigger。回调失败时保留成功前缀并停止；断开应答不重放仪器命令。
4. **兼容性**　对有无 call 的同一实验比较 point 顺序、采集坐标、RTIO 事件与时间戳；用真实 ARTIQ 工具链编译受影响生成程序。原有无 call 的实验和产物照常执行。导出代码的离线验证使用记录器，不操作实验设备。

上述计数基于当前仓库离线编译得到的 point/shot 顺序。它们是拟议功能的验收预期。本文交付设计，本轮没有改动 DSL、worker 或执行硬件实验。
