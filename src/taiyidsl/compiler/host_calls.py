"""Extract host prefixes without moving Python functions into the device IR."""

import math
from dataclasses import replace
from fractions import Fraction

from ..dsl.values import SweepParameter, sweep_parameter_group
from ..ir import CompileError
from ..units import Quantity


def _argument(value, axes, source):
    if isinstance(value, SweepParameter):
        if axes.get(value.name) != value:
            raise CompileError(f"Unbound exp.call parameter {value.name} at {source}")
        return {"axis": value.name}
    if isinstance(value, (Quantity, Fraction)):
        value = float(value.value if isinstance(value, Quantity) else value)
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    if isinstance(value, (list, tuple)):
        kind = "tuple" if isinstance(value, tuple) else "list"
        return {kind: [_argument(v, axes, source) for v in value]}
    if isinstance(value, dict) and all(isinstance(k, str) for k in value):
        return {"dict": {k: _argument(v, axes, source) for k, v in value.items()}}
    raise CompileError(
        f"Unsupported exp.call argument {type(value).__name__} at {source}. "
        "Capture live objects in the callable and pass scan values or literals."
    )


def extract_host_calls(root):
    """Peel call prefixes from the host chain before ordinary backend validation."""
    calls = []

    def visit(node, axes, depth):
        children = node.children
        start = next(
            (i for i, child in enumerate(children) if child.kind != "host_call"),
            len(children),
        )
        body = children[start:]
        scope = (
            "run"
            if node.kind == "experiment"
            else "sweep"
            if body and body[0].kind == "sweep"
            else "shot"
        )
        for child in children[:start]:
            params = child.params
            calls.append(
                {
                    "id": params["id"],
                    "name": params["name"],
                    "source": child.source,
                    "scope": scope,
                    "depth": depth,
                    "args": [_argument(a, axes, child.source) for a in params["args"]],
                    "kwargs": {
                        k: _argument(v, axes, child.source)
                        for k, v in params["kwargs"].items()
                    },
                }
            )
        if len(body) == 1 and body[0].kind in {"average", "sweep"}:
            child = body[0]
            if child.kind == "sweep":
                group = sweep_parameter_group(child.params["parameter"])
                axes = {**axes, **{p.name: p for p in group}}
                depth += 1
            body = [visit(child, axes, depth)]
        return replace(node, children=body)

    return visit(root, {}, 0), calls
