# 光镊单比特 RF：TaiyiDSL 接入说明

这是一条独立入口，和 `RF_TweezerOps` 共用物理操作，但不改 Dashboard 时序。建议依次审读 `tweezer_dsl/rf.py` 的 `one_shot`、`tweezer_dsl/native.py` 的 `create_atoms`、`lib/_TweezerAtoms.py` 的 `initialize_atoms` 和 `image`。默认离线，下面的命令不会提交实验。

## 1. 离线查看一轮实验

```bash
DSL=$PWD  # 从仓库根目录开始
export TAIYIDSL_DEVICE_DB=/path/to/trusted/device_db.py
cd "$DSL/examples/tweezer_native/sources/artiq_master"
export PYTHONPATH="$PWD:$DSL/src${PYTHONPATH:+:$PYTHONPATH}"
"$DSL/.venv/bin/python" -B -m tweezer_dsl.offline
```

在同一 Python 环境或 Notebook 中可以先改一份工作点，再编译。频率用 Hz，时长用秒，电压用 V，衰减用 dB。不要在 Notebook 中导入 `_TweezerAtoms` 或 `_TweezerOps`。

```python
from tweezer_dsl.native import Settings
from tweezer_dsl.offline import offline_lab
from tweezer_dsl.rf import build_rf

cfg = Settings()
cfg.mot["T_compress"] = 120e-3
cfg.mot["f_SWAP_start"] = 93e6
cfg.lac["blue_frequency"] = 108.432e6
cfg.state_prep["duration"] = 15e-6
exp = build_rf(settings=cfg, widths=[0.0, 491.75e-6], shots=2, eom_hz=(0,))
compiled = offline_lab().compile(exp)
print(compiled.camera_plan("science")["points"][0]["frames"])
print(list(compiled.preview_host_calls()))
```

`Settings` 从 `lib/tweezer_parameters.py` 复制各参数组。`mot` 合并 399、556 两组已有的 12 个 MOT 参数，名字和原面板一致；改变配置后要重新构建、编译。`trap['imaging_v']` 和 `trap['blue_lac_v']` 同时决定装载、LAC 与回升的相应阱深。MOT 释放后的背景补偿、H 桥操作、磁场归零及 DDS 通道没有改成任意可扫参数。`compiled` 和相机计划均保留本次参数快照。

当前扫描轴为 `eom_hz → rf_hz → vpp → widths`，每个完整点先连续做完 `shots` 次。缺省 120 点 × 5 发。MOT、LAC、两拍照明、态制备和吹除在每次编译中固定，不会隐式增加扫描轴。

在 [RF 工作本](../../../../../lab_notebooks/yb171/yb171_single_qubit_tuneup_zh_3.ipynb) 中，`atoms = create_atoms(cfg)` 只做一次。更改工作点后重新创建 `atoms`，再重建实验。`atoms.parameters` 是独立副本。`exp.camera` 声明本场相机；`atoms.image("pre", clear_first=True)` 与 `atoms.image("post")` 直接登记帧。`atoms.ramp` 接受工作点名称或电压。旧工作本的双参数构造仍可用，不要再给旧版 `lower_for_readout` 追加第二次读出。

## 2. 时序与设备所有权

| 边界 | 动作 |
| --- | --- |
| 会话初始化 | 生成的根程序负责 core reset 和控制 TTL 空闲电平。RF 适配类不申请 Master 的 scheduler 和未使用的独立 AOM_578_Clock，保留原 DDS 初始化顺序、EEPROM 读取、衰减回读以及 CH3 先归零再切 H 桥。 |
| 前段 | MOT → 装载 → 蓝/红 LAC → GMC → clear/pre → 等 100 ms → GMC → 降阱与稳定。原有 LAC 和 GMC 的快门等待保持不变。前段允许补充 RTIO 余量，不声明总时长。 |
| 定时段 | 从态制备开始核对精确时长；关 Pump 后到 RF 门的间隔由 `prep_to_gate_s` 指定，默认 20 ms。 |
| 门及门后 | TTL14 高电平控制 Rigol；零宽不触发，零 Vpp 等长暗等待。紧随门后执行严格定时的 50 ms 变阱 + 10 ms 稳定。 |
| 每发收尾 | 显式 `tail` 操作在同一顶层 kernel 内按顺序执行：吹除后直接升阱，不额外在浅阱等 20 ms；末拍 post → 退偏置场 → `restore` 和 `reset_to_idle`（映射到基类 `initialization`）。含阻塞等待，不强行声明精确总时长。 |
| 整场结束 | 适配类关 Probe、Pump 和相机触发；`run_rf` 的 `finally` 对外置信号源执行 `disarm()`。 |

本机时间合约：ARTIQ 9、1 ns/mu、8 ns 粗时钟；Probe 两个通道分别在不同 Urukul，使用单音连续相位、独立 IO_UPDATE，SPI 分频 DDS=2、ATT=6。DDS 写入含 IO_UPDATE 为 1256 ns、衰减写入为 1600 ns。默认态制备占 20.017856 ms。默认照明 50 ms，TTL5 电平宽度计入提前触发和 DDS 开销，为 **51.006368 ms**，不是相机实测曝光时间。适配器只在自身成像入口向上对齐粗时钟（0–7 ns）。EEPROM 读出的细延时若超出 0–7 mu、成像宽度或严格段游标不符则报错；不放宽时间检查。更换驱动、硬件或时钟后需重新核对。

## 3. 接入现有 Notebook 的边界

- 原教程的 `artiq_spectrum` descriptor 在构造 `DeviceSetup` 前增加下列两项即可编排 TTL14，保留原有 Spectrum 组。此 RF 实验不播放 AWG，也不靠 TTL20/21 发 RF 门。`offline_lab()` 的 core 已断开、卡是占位项，**不可用于上机**。混合后端连接时仍会探测所配置的卡；没有实现无卡硬件后端。

```python
descriptor["channels"]["rf_gate"] = {"instrument": "core", "device": "ttl_RF_Gate_Trig"}
descriptor["signals"]["rf_gate"] = "rf_gate"
```

- 实机前需要确认接线、卡配置、门低电平、光路、EEPROM 延时、相机读回及实际触发间隔。必须使用已绑定 `science` 的实验室 session、同一份正极性 `trigger_width` 相机配置，以及在调用 `session.run` 的主机上可用的驱动或代理。不要让 Dashboard 和 DSL 同时控制台架。
- 对接入口为 `tweezer_dsl.rf.run_rf(lab, session, *, rigol, synthhd, camera_profile, ...)`，不在此自动连接设备。Rigol 对象提供 `arm(hz, vpp)` 和 `disarm()`；SynthHD 对象提供 `read_channel(0)`、`configure(0, hz, dbm)`。EOM 改频后保留 100 ms 等待；`eom_hz=(0,)` 时不访问 SynthHD。未绑定驱动的 `build_rf()` 仅供离线编译，正式运行的根回调会拒绝继续。请勿绕过 `run_rf` 的关源保护。
- 相机每发槽位固定为 0=clear、1=pre、2=post。外层声明不会重复发触发。clear 只有账本记录，不要求 TIFF。`tweezer_dsl.frames.image_pairs(run_directory)` 检查完整运行回执、序号和同发身份后返回图像路径与扫描坐标。不要直接给只支持两槽位的旧教程分析函数读取；站点阈值、曝光标定和拟合另行验收。

## 4. 重复离线验证

接第 1 节的 shell 环境，选一个未使用的导出目录。第二个环境只加载可信的本地导出物，删除控制器配置，使用 `CommKernelDummy`；不运行实验，不读取真实 EEPROM。

```bash
"$DSL/.venv/bin/python" -B ../tests/test_tweezer_dsl.py -v
OUT="$DSL/output/probe2-offline"
"$DSL/.venv/bin/python" -B -m tweezer_dsl.offline --export "$OUT"
"$DSL/local_config/hardware-worker/bin/taiyidsl-artiq-python" -B ../tests/check_tweezer_artiq.py "$OUT" --device-db "$TAIYIDSL_DEVICE_DB"
```

主机测试覆盖完整门宽计划、工作点快照、零幅/零宽、伪仪器调用与异常清理、三帧配对。第二步编译初始化、代表性门宽和收尾内核，再用虚拟时钟和驱动的 Python 实现核对时间。两者都不能证明物理光强、机械快门、实际曝光、实时余量或传输可靠性。
