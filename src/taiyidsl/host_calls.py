"""Run-local host call boundaries shared by preview, workers and direct sessions."""

import inspect

from .host_plan import execution_order


class HostCallSchedule:
    def __init__(self, plan, axis_indices):
        self.calls = plan["calls"]
        self.indices = axis_indices
        self.cyclic = plan["averaging_mode"] == "cyclic"
        self.chunk = {}
        if plan["averaging_scope"] == "chunk":
            self.chunk = {p: c["index"] for c in plan["chunks"] for p in c["points"]}
        self.previous_round = None
        self.previous_axes = ()

    def due(self, point=None, shot=None):
        if point is None:
            yield from (site for site in self.calls if site["scope"] == "run")
            return
        current_round = (self.chunk.get(point), shot if self.cyclic else None)
        axes = self.indices[point]
        for site in self.calls:
            depth = site["depth"]
            if site["scope"] == "shot" or (
                site["scope"] == "sweep"
                and (
                    current_round != self.previous_round
                    or axes[:depth] != self.previous_axes[:depth]
                )
            ):
                yield site
        self.previous_axes, self.previous_round = axes, current_round

    def dispatch(self, invoke):
        def boundary(point=None, shot=None):
            for site in self.due(point, shot):
                invoke(site, point, shot)

        return boundary


def _resolve(value, coordinates):
    if not isinstance(value, dict):
        return value
    if "axis" in value:
        return coordinates[value["axis"]]
    if "dict" in value:
        return {k: _resolve(v, coordinates) for k, v in value["dict"].items()}
    if "tuple" in value:
        return tuple(_resolve(v, coordinates) for v in value["tuple"])
    return [_resolve(v, coordinates) for v in value["list"]]


def call_arguments(site, coordinates):
    args = [_resolve(v, coordinates) for v in site["args"]]
    kwargs = {k: _resolve(v, coordinates) for k, v in site["kwargs"].items()}
    return args, kwargs


def missing_binding_message(site):
    return (
        f"Missing exp.call binding for {site['name']} at {site['source']}; "
        "rebuild the Experiment and use session.run(compiled)"
    )


def bound_calls(compiled):
    calls = compiled.host_execution_plan.get("calls", ())
    if not calls:
        return None
    bindings = compiled._call_bindings
    for site in calls:
        if not 0 <= site["id"] < len(bindings) or not callable(bindings[site["id"]]):
            raise ValueError(missing_binding_message(site))

    def invoke(site, point, shot):
        coordinates = {} if point is None else compiled.points[point].coordinates
        args, kwargs = call_arguments(site, coordinates)
        try:
            result = bindings[site["id"]](*args, **kwargs)
            if (
                inspect.isawaitable(result)
                or inspect.isgenerator(result)
                or inspect.isasyncgen(result)
            ):
                if inspect.iscoroutine(result) or inspect.isgenerator(result):
                    result.close()
                raise TypeError("exp.call requires a synchronous function")
        except BaseException as error:
            error.add_note(
                f"exp.call {site['name']} at {site['source']} "
                f"(point={point}, shot={shot})"
            )
            raise

    return invoke


def scheduled_calls(compiled):
    plan = compiled.host_execution_plan
    if not plan.get("calls"):
        return
    schedule = HostCallSchedule(plan, [p.axis_indices for p in compiled.points])
    for site in schedule.due():
        yield site, None, None
    if all(site["scope"] == "run" for site in schedule.calls):
        return
    for point, shot in execution_order(plan):
        for site in schedule.due(point, shot):
            yield site, point, shot
