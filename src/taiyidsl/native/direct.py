"""Bind imported component methods and lower their call sites into a NativeProgram."""

from __future__ import annotations

import ast
import copy
from collections.abc import Mapping
from functools import partial

from ..dsl._context import _builder, _source
from ..ir import CompileError
from .audit import _Audit, _path
from .components import NativeModule, NativeProgram, NativeStage, _signature
from .declarations import _identifier, _NativeCall, _validate_stage


def infer_resources(package):
    """Infer literal device bindings along the effective build and super chain."""
    audit = _Audit(package)
    owner = audit.methods.get("build")
    failure = "Cannot infer native resources from this build; supply explicit resources"
    if not owner or {"get_device", "setattr_device"} & audit.methods.keys():
        raise ValueError(failure)
    resources = []
    while owner:
        _, class_name, method = audit.functions[owner]
        follows_super = False
        for call in (node for node in ast.walk(method) if isinstance(node, ast.Call)):
            path = _path(call.func)
            if path in (("self", "setattr_device"), ("self", "get_device")):
                if (
                    len(call.args) != 1
                    or call.keywords
                    or not isinstance(call.args[0], ast.Constant)
                    or not isinstance(call.args[0].value, str)
                ):
                    raise ValueError(failure)
                name = call.args[0].value
                if name != "core" and name not in resources:
                    resources.append(name)
            elif (
                isinstance(call.func, ast.Attribute)
                and call.func.attr == "build"
                and isinstance(call.func.value, ast.Call)
                and _path(call.func.value.func) == ("super",)
                and not call.func.value.args
                and not call.func.value.keywords
            ):
                follows_super = True
            elif path != ("super",):
                raise ValueError(failure)
        if not follows_super:
            break
        parents = audit.mro[audit.mro.index(class_name) + 1 :]
        owner = next(
            (f"{base}.build" for base in parents if f"{base}.build" in audit.functions),
            None,
        )
    if not resources:
        raise ValueError(failure)
    return resources


def direct_methods(component, name, methods, shared):
    if methods is None:
        if shared:
            raise ValueError("Direct shared_resources requires registered methods")
        return {}
    _identifier(name, "native component name")
    if isinstance(shared, str):
        raise TypeError("shared_resources requires a collection of device names")
    shared = tuple(shared)
    if not set(shared) <= set(component["resources"]):
        raise ValueError(
            "Shared resources must be listed among the component resources"
        )
    package = {
        "kind": "direct_native",
        "name": name,
        "component": component,
        "shared_resources": shared,
    }
    if not isinstance(methods, Mapping):
        if not isinstance(methods, (tuple, list)) or len(set(methods)) != len(methods):
            raise TypeError(
                "methods requires unique method names or a mapping of contracts"
            )
        methods = dict.fromkeys(methods)
    if not methods:
        raise ValueError("Register at least one native method")
    calls = {}
    for method, spec in methods.items():
        _identifier(method, "native method")
        if method.startswith("_") or hasattr(NativeModule, method):
            raise ValueError(f"Native method name {method!r} is reserved")
        spec = {} if spec is None else copy.deepcopy(dict(spec))
        if extra := set(spec) - {
            "timing",
            "duration",
            "phase_sensitive",
            "end_boundary",
            "frame",
        }:
            raise ValueError(f"Unknown native method options: {sorted(extra)}")
        signature = _signature(component, method)
        frame = spec.pop("frame", None)
        if frame is not None and "frame" in signature.parameters:
            raise ValueError(
                f"Kernel parameter frame conflicts with camera labels on {method}"
            )
        if frame is not None and not callable(frame):
            if (
                not isinstance(frame, Mapping)
                or not {"device", "polarity", "width"} <= frame.keys()
                or set(frame) - {"device", "polarity", "width", "kind"}
            ):
                raise ValueError(
                    "A frame requires device, polarity, width and optional kind"
                )
            if frame["device"] not in component["resources"]:
                raise ValueError(
                    f"Native camera device {frame['device']!r} is undeclared"
                )
        timing = spec.pop("timing", "auto")
        if timing == "auto":
            timing = ("prefix", "suffix")
        if isinstance(timing, tuple):
            if timing not in (
                ("prefix", "suffix"),
                ("prefix", "tail"),
                ("prefix", "suffix", "tail"),
            ):
                raise ValueError("Expected prefix followed by suffix and/or tail")
            if "suffix" not in timing and spec.get("duration") is not None:
                raise ValueError("A duration requires a strict native stage")
            if spec.get("phase_sensitive") or spec.get("end_boundary") is not None:
                raise ValueError(
                    "Declare explicit native timing for phase or boundary metadata"
                )
            if spec.get("duration") is not None:
                _validate_stage("suffix", spec["duration"], False, None)
        else:
            _validate_stage(
                timing,
                spec.get("duration"),
                spec.get("phase_sensitive", False),
                spec.get("end_boundary"),
            )
        calls[method] = partial(_call, package, method, signature, frame, timing, spec)
    return calls


def _call(package, method, signature, frame, timing, spec, /, *args, **kwargs):
    exp = _builder()
    parent = exp._stack[-1]
    if parent.kind != "realtime":
        raise ValueError("Native calls must be direct realtime children")
    label = kwargs.pop("frame", method) if frame is not None else None
    bound = signature.bind(*args, **kwargs)
    bound.apply_defaults()
    frames = []
    if frame is not None:
        if not exp._cameras:
            raise ValueError(
                "Native imaging calls require exp.camera in this experiment"
            )
        camera = next(iter(exp._cameras.values()))
        records = (
            frame(label, **bound.arguments)
            if callable(frame)
            else [dict(frame, label=label)]
        )
        frames = [camera.native_frame(**record) for record in records]
        if not frames:
            raise ValueError("A native imaging call must declare its frames")
    if isinstance(timing, tuple):
        # The first post-control phase wins. Only an explicit opt-in permits
        # the same method to be reused once a runtime tail has begun.
        previous = parent.children[-1] if parent.children else None
        if previous is None or (
            previous.kind == "native_call" and previous.params["timing"] == "prefix"
        ):
            timing = "prefix"
        elif previous.kind == "native_call" and previous.params["timing"] == "tail":
            timing = timing[-1]
        else:
            timing = timing[1]
    options = (
        (None, False, None)
        if timing in {"prefix", "tail"}
        else (
            spec.get("duration"),
            spec.get("phase_sensitive", False),
            spec.get("end_boundary"),
        )
    )
    _validate_stage(timing, *options)
    _NativeCall(package, method, timing, *options)(*bound.args)
    node = parent.children[-1]
    node.params["camera_frames"] = frames
    node.source = _source(skip=(__file__,))


def compose_direct_calls(calls):
    """Replace pending calls only in the detached compiler tree."""
    components, shared, stages = {}, {}, {}
    for index, node in enumerate(calls):
        p = node.params
        package = p["package"]
        if package.get("kind") != "direct_native":
            raise CompileError(
                "Use one native authoring style per realtime body: "
                "direct NativeModule calls or an explicit NativeProgram"
            )
        name, component = package["name"], package["component"]
        if components.setdefault(name, component) != component:
            raise CompileError(
                f"Conflicting native module {name!r}; assign distinct names"
            )
        for device in package["shared_resources"]:
            shared.setdefault(device, set()).add(name)
        site = f"{name}_{p['method']}_{index}"
        stages[site] = NativeStage(
            name,
            p["method"],
            p["timing"],
            p["duration"],
            p["phase_sensitive"],
            p["end_boundary"],
            tuple(p.pop("camera_frames")),
        )
        p["method"] = f"_taiyi_stage_{site}"
    # A module can also be used without the other participants in a shared line.
    sharing = {
        device: [name for name in components if name in participants]
        for device, participants in shared.items()
        if sum(device in item["resources"] for item in components.values()) > 1
    }
    descriptor, _ = NativeProgram._assemble(components, stages, sharing)
    for node in calls:
        node.params["package"] = descriptor
