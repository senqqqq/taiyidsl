# 用 TaiyiDSL 触发 image_cap 采图

一场实验使用一台滨松 ORCA-Quest 2 或 MindVision。ARTIQ 发 TTL，image_cap 在相机电脑上收图和保存原始数据。使用 `lab.compile(exp)` 生成整场计划，再在 `session.run()` 绑定服务。编译计划将不同扫描点的帧布局各存一份，平均轮次使用单独的重复计数。

[双卡 + Quest 实机 Notebook](../examples/artiq_spectrum/dual_ttl_bench_zh.ipynb) 保留两个台架实验。默认仅编译；实机配置从本机 `local_config/dual_ttl_bench.json` 读取。「test cam」演示一次连接、多次独立运行和最终释放。

## 在 realtime 中调用已有的原生 ARTIQ 函数

[qCMOS 单脉冲示例](../examples/artiq_spectrum/native_camera_scan_simple.py)只让 ORCA 的触发线拉高 100 µs，再拉低。它不打开相机、不开成像光，不执行 Clear、MOT 或态制备。从项目根目录运行：

```shell
python -m examples.artiq_spectrum.native_camera_scan_simple         # 单个 shot、一次触发
python -m examples.artiq_spectrum.native_camera_scan_simple --scan  # 每个 shot 在 RF 门前、门后各一次
```

这两条命令均只编译和导出，不会发出 TTL。默认示例没有 RF 门，`end_of_shot` 是不产生输出的 DSL 屏障。可选扫描保留六个参数点、两轮平均，共 24 个预期图像帧；`lab_simulated.json` 中的门配置仅供离线演示。门长不是相机恢复时间；上机连拍前应核实实际 ROI 和曝光模式下的最短间隔。

[原生实现](../examples/artiq_spectrum/native/imaging.py)的 `take_image()` 只有 `on()`、`delay()`、`off()`。设备名 `ttl_Orca_Cam` 由各台架的 ARTIQ 设备表解析；请独立核对实际通道，不要用编译夹具推断接线。主机声明中的 `PULSE_WIDTH` 同时传给内核、阶段时长和相机帧计划。100 µs 是 TTL 高电平宽度，不是实测曝光时间。

Notebook 从项目根目录导入主机声明即可，不要把原生 `Imaging` 类导入 DSL 环境，也不需要在 cell 中定义 `__file__`：

```python
from examples.artiq_spectrum.native_camera_scan_simple import (
    build_trigger_test,
    imaging,
)

compiled = lab.compile(build_trigger_test())  # lab 是已构建的混合 LabConfig，不连接设备
print(compiled.camera_plan("science")["points"][0]["frames"])
```

在自己的 `realtime()` 里直接写 `imaging.take_image()`；`imaging.take_image(frame="before_gate")` 则给同一个脉冲加标签，不再发一次 TTL。改动内核后，重新加载主机声明并重新构建、编译实验（Notebook 可重启内核）。若将现场设备表裁剪后交给 worker，应在构建 `DeviceSetup` 前保留 `ttl_Orca_Cam` 及其别名目标，或在此键下提供已解析的 `TTLOut` 记录；只有 `core` 和 AWG 触发线的设备表不足以运行拍摄。用于编译的[离线相机设备片段](../examples/artiq_spectrum/native/device_db_offline.json)不应替代现场设备表。

### 查看显式组合写法

下面是另一份使用 `native_stages/` 合成设备的四帧教程；它的成像光、MOT 和 Clear 不是上面 qCMOS 模块的一部分。

`exp.camera()` 是定义实验的 Python 接口，返回这台逻辑相机的声明对象。真正开成像光、发触发和关光的是实验室的 `@kernel` 方法。对已有原生方法，给它声明会产生的帧，然后在 `realtime()` 中调用对应的阶段。下面是[可运行示例](../examples/artiq_spectrum/native_camera_scan.py)里的实验体。

```python
with exp.average(2), exp.sweep(bias), exp.sweep(width), exp.realtime():
    native.before_mot()  # 调用 clear kernel，真实发一个 TTL
    native.prepare_mot()
    native.before_stateprep()  # 调用 take_image kernel
    native.state_prep(50 * ms)
    native.before_gate()  # 同一个 kernel，帧标签不同
    with exp.triggered_sequence(group="qubit_awg"):
        play(q.rf, Square(width, amplitude=0.2, frequency=30_000))
    native.after_gate()
```

示例里的 `native.before_gate` 是以下声明注册到 `NativeProgram` 的阶段。`native_frame` 描述原生函数已经产生的边沿。相机不会因这条声明收到第二个触发。

```python
camera = exp.camera(
    "science",
    profile={
        "exposure_control": "trigger_width",
        "trigger_polarity": "positive",
    },
)
before_gate = NativeStage(
    "imaging",
    "take_image",
    timing="prefix",
    camera_frames=(
        camera.native_frame(
            "before_gate", device="native_camera", polarity="positive", width=10 * us
        ),
    ),
)
```

[原生实现](../examples/artiq_spectrum/native_stages/imaging.py)在 `take_image` 中控制成像光和相机 TTL。混合后端按每个扫描点生成一个顶层 kernel，依次调用注册的原生方法并启动 Spectrum。原生准备阶段遵循 `prefix`、定时阶段及门序列结束后 `suffix` 的顺序。含阻塞等待的原生读出可以在 `suffix` 后显式调用 `timing="tail"` 的方法；`after_shot` 和 `after_shot_frames` 仍支持旧组件，同一次曝光不要重复声明。纯 ARTIQ 实验可以用下节的 DSL 脉冲接口。Spectrum 卡内已开始播放的波形遵循自己的采样时序。

MOT 教程现有的 `read_and_restore()` 间接调用 `imaging_399_hor()`，已经产生三次下降沿。应把三个有序帧角色登记到 `after_shot_frames`，并使用与该波形匹配的相机配置。原生代码的位置已知而准确时刻未知时，计划保存先后顺序，`start_s` 为 `None`。实验室仍需核对原生方法的真实触发、有效电平和相邻脉冲的间隔。

从项目根目录运行以下命令可生成示例导出并检查每点的完整 kernel。示例使用合成设备，不会连接仪器。

```shell
python -m examples.artiq_spectrum.native_camera_scan
```

## 只需由 DSL 发 TTL 时

```python
from taiyidsl import Experiment, delay, ms, us

exp = Experiment("one_image", [q])
camera = exp.camera(
    "science",
    signal=q.readout,
    width=8 * us,
    profile={
        "exposure_control": "fixed",
        "trigger_polarity": "positive",
        "exposure_s": 0.001,
        "min_trigger_interval_s": 0.050,
    },
)
with exp.average(2), exp.realtime():
    camera.imagetrig("atoms")
    delay(q.readout, 60 * ms)
compiled = lab.compile(exp)
plan = compiled.camera_plan("science")
```

这里的 `imagetrig` 直接生成一个带标签的 TTL 脉冲。`imageclear` 产生一次需要相机读出的清场帧。每个点可有不同数量的帧；在 `plan["points"]` 查看角色，在 `plan["execution"]` 查看扫描与平均顺序。`camera.absorption(...)` 和 `camera.fluorescence(...)` 可生成常用分组。`before_frame` 回调在构建实验时为角色写入照明控制。固定曝光模式由相机设置曝光时间；电平曝光模式由发出的脉宽决定曝光。逐帧荧光 Clear 使用高有效脉宽配置。

上例使用固定曝光。`profile.min_trigger_interval_s` 约束相邻两个有效边沿的起点间隔，编译结果保存在 `plan["timing"]["min_known_interval_s"]`。配置相机时，服务还会检查适用于该曝光模式的设备读回。

脉宽曝光可同时填写 `profile.min_rearm_s`，以秒给出前一脉冲结束到下一脉冲开始必须保留的空闲时间。编译器使用每个实际脉冲的结束边沿，跨扫描点、跨 shot 也会检查。`plan["timing"]["min_known_inactive_s"]` 是已知间隔中的最小值。高有效触发检查低电平空隙，低有效触发检查高电平空隙。例如，有效边沿相隔 20 ms，前一脉冲宽 1 ms 时剩余 19 ms，宽 15 ms 时只剩余 5 ms。若该配置实测需要 8 ms 恢复，后者会被拒绝。这个数值示例用于说明计算方法。

原生段无法确定边沿时刻时，`unknown_intervals` 会标记这一限制；没有可计算的间隔时最小值为 `None`。请按实际机型、ROI、位深和曝光模式，用示波器或相机 Trigger Ready 信号验证最紧凑的脉冲组合，再记录现场适用的阈值。

## 启动和执行

在相机项目环境的终端启动服务。下例在回环地址监听并使用模拟设备。使用实验相机时，选择 `--backend dcam` 或 `--backend mindvision`，提供实际的 SDK/设备参数和归档目录，去掉 `--simulate`。跨电脑可用本机回环端口的 SSH 隧道；直接在实验局域网监听时，服务要求环境变量 `IMAGE_CAP_TOKEN`，客户端传入同一令牌。

```shell
python acquisition_http.py --backend dcam --simulate --output results/dsl
python app.py --service http://127.0.0.1:8765
```

保存和显示分开运行，关闭观察窗口不影响采集。模拟相机通过模拟边沿输入产生图像。端到端验收显式启用服务的 `--allow-simulated-triggers`，从隔离 worker 的提交记录和编译出的物理 TTL 驱动它。

```python
from taiyidsl.runtime.camera_client import ImageCapClient

client = ImageCapClient("http://127.0.0.1:8765")
with lab.connect() as session:
    receipt = session.run(compiled, cameras={"science": client})
print(receipt["hardware_status"], receipt["camera_receipt"]["manifest"])
```

### 多场独立实验：一个 session 只打开一次相机

ARTIQ 或 ARTIQ/Spectrum 的硬件 session 可选用 QuestMOT 的持久连接。`lab.connect()` 本身不会占相机；`connect_camera()` 成功返回时已独占打开并核对采集配置，但尚未布防。默认地址是 `http://127.0.0.1:8765`，也可用环境变量 `QUEST_DSL_URL` 指定，认证令牌取自 `IMAGE_CAP_TOKEN`。不必显式创建 HTTP client；如需自定义超时或目标，可传 `client=ImageCapClient(...)`。编译和定义实验始终不连设备。

```python
with lab.connect() as session:
    camera = session.connect_camera("science", profile=cam_profile)
    rabi_receipt = session.run(rabi_compiled)
    ramsey_receipt = session.run(ramsey_compiled)
    echo_receipt = session.run(
        echo_compiled, cameras={"science": camera}
    )  # 等价的显式绑定
```

Notebook 可把 `session = lab.connect()`、`session.run(...)`、`session.close()` 分格执行。只想交还相机则用 `camera.disconnect()`，不要在仍运行时断开。每场仍独立准备归档、确认布防、核对全部帧并停止采集；配置相同复用上次硬件回读，改变硬件设置时重新配置。帧间隔按**本场计划**重新校验，不复用上一场的时序许可。每场有自己的 `run_id`、TIFF 和回执，`camera_receipt["readback"]["configuration_source"]` 可区分 `session_reused` 和 `session_configured`。运行间以后台心跳保持连接；内核丢失后服务超时释放。采集故障不会静默沿用之前的设备状态，恢复时先关闭旧绑定再重新连接。旧式直接把 `ImageCapClient` 传给未绑定相机的 `session.run` 仍按场打开、关闭设备。

服务先接收整场计划并配置相机。配置成功后，实验控制端每秒续约一次，设备初始化期间也会续约。worker 建立触发线的空闲电平并收到相机 arm 确认后，才提交首个 shot。随后收帧、写盘和预览并行，下一 shot 可以在上一 shot 的图像抵达主机前提交。界面顶部分别显示硬件 shot、收到帧、已写图和 Clear 数，图像下方显示该图自己的坐标、固定实验参数、标签与帧号。反复扫描到相同参数值时，以 run、point、shot、attempt 和帧槽位判定记录身份。

最后一个 shot 完成后，session 等待在途帧和原图归档，返回相机服务主机上的清单路径。相机故障时 worker 在下一可控的提交边界停止；已经提交的 shot 可收尾。主机硬件结果、最后提交的 shot 和采集结果分别写入 `execution_receipt.json`。连接中断时可用 `client.status(run_id)` 查询已有归档。普通 TTL 没有 shot ID，按顺序与总数对账不能排除一枚漏触发恰被杂散边沿替代。收到无法定位的缺帧或额外帧时，归档保留原始候选像素并标记归属不确定。

## 离线复验偏压扫描

在两个项目的开发环境均已就绪的 Windows 机器上，从 TaiyiDSL 根目录运行以下命令。测试会在本机临时端口启动 image_cap 的模拟服务；相机项目的位置由环境变量指定。

```powershell
$env:TAIYIDSL_TEST_IMAGE_CAP = 'C:/AIproject/image_cap'
& ./.venv/Scripts/python.exe -m pytest -q tests/test_image_cap_integration.py
```

两种后端都扫描 10、20 mV 与 1、2、3 ms 的组合，循环两轮。测试在观察到第二个 kernel 提交后才向相机交付首帧，核对 cell 进度、偏压设置回调和 12 个 shot 的回执，再逐条检查 48 个帧槽位、36 张原始 TIFF 和 12 次 Clear。另一个用例故意漏掉唯一的触发，验证硬件执行回执已完成、采集回执失败，且归属待确认从第一帧开始。
