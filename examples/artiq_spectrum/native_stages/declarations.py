"""Host declarations only: importing this module never imports ARTIQ."""

from pathlib import Path

from taiyidsl import us
from taiyidsl.native import NativeModule, NativeProgram, NativeStage

HERE = Path(__file__).resolve().parent

# 实验室在这里维护导出的原生方法及其契约。entry 指向实际执行的 ARTIQ 类。
# 两个模块共用 native_prepare。MOT 负责初始化这根 TTL，每个 shot 结束后关断。
mot = NativeModule.from_package(
    root=HERE.parent,
    entry="native_stages.mot:MOT",
    methods=["prepare_MOT"],
    shared_resources=["native_prepare"],
    initialize="initialize",
    after_shot="after_shot",
)
state = NativeModule.from_package(
    root=HERE.parent,
    entry="native_stages.state_prep:StatePreparation",
    name="state",
    methods=["state_prep"],
    shared_resources=["native_prepare"],
)

# imaging.py 发实际 TTL。此处描述一次脉冲对应的帧、有效电平和宽度。
# 修改 kernel 脉冲时同时更新此契约。duration 是门后成像阶段的完整执行时长。
_IMAGE_DURATION = 10 * us
_FRAME = {"device": "native_camera", "polarity": "positive", "width": _IMAGE_DURATION}
imaging = NativeModule.from_package(
    root=HERE.parent,
    entry="native_stages.imaging:Imaging",
    initialize="initialize",
    methods={
        "clear": {"duration": _IMAGE_DURATION, "frame": {**_FRAME, "kind": "clear"}},
        "take_image": {"duration": _IMAGE_DURATION, "frame": _FRAME},
    },
)


def build_native_program(*, readout_module=None, readout_phase_sensitive=True):
    """Four independent objects, with one owner of the shared preparation TTL."""

    def module(name, class_name, resources, **hooks):
        return NativeModule.from_package(
            root=HERE.parent,
            entry=f"native_stages.{name}:{class_name}",
            resources=resources,
            **hooks,
        )

    return NativeProgram(
        modules={
            "mot": module(
                "mot",
                "MOT",
                ("native_prepare",),
                initialize="initialize",
                after_shot="after_shot",
                finalize="finalize",
            ),
            "cooling": module("cooling", "Cooling", ("native_prepare",)),
            "state": module("state_prep", "StatePreparation", ("native_prepare",)),
            "readout": readout_module
            or module(
                "readout", "Readout", ("native_camera",), initialize="initialize"
            ),
        },
        stages={
            "prepare_MOT": NativeStage("mot", "prepare_MOT", timing="prefix"),
            "GM_cooling": NativeStage(
                "cooling",
                "GM_cooling",
                timing="timed",
                duration=20 * us,
                end_boundary="preparation TTL falling edge",
            ),
            "state_prep": NativeStage(
                "state",
                "state_prep",
                timing="timed",
                duration=8 * us,
                end_boundary="final preparation TTL falling edge",
            ),
            "readout": NativeStage(
                "readout",
                "execute_readout",
                timing="suffix",
                duration=10 * us,
                phase_sensitive=readout_phase_sensitive,
            ),
        },
        shared_resources={"native_prepare": ("mot", "cooling", "state")},
    )
