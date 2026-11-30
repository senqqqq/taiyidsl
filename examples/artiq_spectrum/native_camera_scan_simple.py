"""用三个原生模块完成 MOT、态制备、门操作及相机读出。

从项目根目录离线运行：
    python -m examples.artiq_spectrum.native_camera_scan_simple

1. native_stages/ 中保存 MOT、态制备和成像的原生 ARTIQ 类。
   declarations.py 导出可在 realtime() 内调用的对象。更改帧标签或扫描点时，
   只需修改下面的实验体。更换清理钩子、修改脉宽或改变定时约定时，更新相应声明。
2. main() 使用离线设备表编译，打印帧顺序并导出每个扫描点的完整 kernel。
   clear 和三次 take_image 对应四个物理触发。光开关和 TTL 由 imaging.py 执行。
3. 换用实验室原生方法和现场 LabConfig 后，可在 notebook 运行：

       receipt = run_with_camera(lab, camera_url, camera_profile=measured_profile)
       print(receipt["hardware_status"], receipt["camera_receipt"]["manifest"])

   measured_profile 应包含与真实脉冲相符的曝光模式、极性及该配置的实测时序。
"""

from pathlib import Path

from taiyidsl import Experiment, LabConfig, Qubit, Square, SweepParameter, ms, play
from taiyidsl.runtime.camera_client import ImageCapClient

if __package__:
    from .native_stages.declarations import imaging, mot, state
else:
    from native_stages.declarations import imaging, mot, state

HERE = Path(__file__).resolve().parent


def build_experiment(*, camera_profile=None):
    q = Qubit("q")
    exp = Experiment("native_camera_bias_scan", [q])
    if camera_profile is None:
        camera_profile = {
            "exposure_control": "trigger_width",
            "trigger_polarity": "positive",
        }
    exp.camera("science", profile=camera_profile)

    # bias_mV 记录以 mV 表示的读数。本离线实验仅扫描坐标，不调节电源。
    bias = SweepParameter("bias_mV", [10, 20], unit="dimensionless")
    width = SweepParameter("duration", [1, 2, 3], unit="us")
    gate = Square(width, amplitude=0.2, frequency=30_000)

    with exp.average(2), exp.sweep(bias), exp.sweep(width), exp.realtime():
        imaging.clear(frame="before_mot")
        mot.prepare_MOT()
        imaging.take_image(frame="before_stateprep")
        state.state_prep(50 * ms)
        imaging.take_image(frame="before_gate")
        with exp.triggered_sequence(group="qubit_awg"):
            play(q.rf, gate)
        imaging.take_image(frame="after_gate")
    return exp


def run_with_camera(lab, camera_url, *, camera_profile, token=None):
    """调用端提供已核对的设备映射、现场曝光配置与实测恢复间隔。

    本例的 MOT、态制备和成像方法使用示范 TTL。用于实际原子实验时，
    在 declarations 中选择实验室方法并核对它们的资源、脉冲及时间约定。
    """
    compiled = lab.compile(build_experiment(camera_profile=camera_profile))
    client = ImageCapClient(camera_url, token=token)
    with lab.connect() as session:
        return session.run(compiled, cameras={"science": client})


def main():
    lab = LabConfig.load(HERE / "lab_simulated.json")
    compiled = lab.compile(build_experiment())
    plan = compiled.camera_plan("science")
    print(
        f"{plan['total_shots']} shots, {plan['total_frames']} triggers "
        f"({plan['total_clear']} clear, {plan['total_images']} images)"
    )
    print("每个 shot 的帧顺序", [slot["label"] for slot in plan["points"][0]["frames"]])
    print(compiled.export(Path("output/native_camera_scan_simple"))["source"])


if __name__ == "__main__":
    main()
