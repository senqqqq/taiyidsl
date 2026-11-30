"""Host callbacks and one-way progress events on the worker's command pipes."""

import json

from ..host_calls import scheduled_calls
from ..host_plan import execution_order
from ._cleanup import run_cleanup


def send_message(stream, message):
    stream.write(json.dumps(message) + "\n")
    stream.flush()


def remote_calls(run_id, incoming, outgoing):
    sequence = 0

    def request(site, point, shot):
        nonlocal sequence
        sequence += 1
        token = {"run_id": run_id, "sequence": sequence}
        send_message(
            outgoing,
            {
                "event": "host_call",
                **token,
                "site": site["id"],
                "point": point,
                "shot": shot,
            },
        )
        line = incoming.readline()
        location = (
            f"exp.call {site['name']} at {site['source']} (point={point}, shot={shot})"
        )
        if not line:
            raise RuntimeError(
                f"Host disconnected during {location}; outcome is unknown"
            )
        ack = json.loads(line)
        if ack.get("command") != "call_result" or any(
            ack.get(k) != v for k, v in token.items()
        ):
            raise RuntimeError(f"Invalid exp.call acknowledgement for {location}")
        if ack.get("ok") is not True:
            raise RuntimeError(f"{location} failed: {ack.get('error')}")

    return request


def remote_camera_arm(run_id, incoming, outgoing):
    """One handshake after the initialization kernel has established idle levels."""
    send_message(outgoing, {"event": "camera_arm", "run_id": run_id})
    line = incoming.readline()
    if not line:
        raise RuntimeError("Session disconnected before camera ready")
    ack = json.loads(line)
    if ack.get("command") != "camera_ready" or ack.get("run_id") != run_id:
        raise RuntimeError("Unexpected camera-ready acknowledgement")
    if ack.get("ok") is not True:
        raise RuntimeError(f"Camera failed to arm: {ack.get('error')}")


def receive_run(run_id, compiled, invoke, read, outgoing, tracker=None, camera=None):
    submissions = (
        execution_order(compiled.host_execution_plan) if camera is not None else None
    )
    arm_requested = False
    armed = False
    active_shot = None

    def next_response(timeout):
        nonlocal arm_requested, armed, active_shot
        message = read(timeout)
        while message.get("event") in ("progress", "camera_arm"):
            if tracker is None or message.get("run_id") != run_id:
                raise RuntimeError("Unexpected worker progress event")
            if message["event"] == "camera_arm":
                if camera is None or arm_requested:
                    raise RuntimeError("Unexpected camera arm request")
                arm_requested = True
                ack = {"command": "camera_ready", "run_id": run_id}
                tracker.stage("camera_arming")
                try:
                    camera.arm()
                except BaseException as error:
                    reason = str(error)

                    def abort_arm():
                        send_message(outgoing, {**ack, "ok": False, "error": reason})
                        next_response(30)  # Wait for worker and native cleanup.

                    run_cleanup([("reject camera arm", abort_arm)], primary_error=error)
                    raise
                armed = True
                send_message(outgoing, {**ack, "ok": True})
                message = read(timeout)
                continue
            point, shot = message["point"], message["shot"]
            if camera is not None and point is not None and not armed:
                raise RuntimeError("Worker began camera shot before camera ready")
            if message["stage"] == "shot_submitted":
                if (
                    active_shot is not None
                    or submissions is None
                    or (next(submissions, None) != (point, shot))
                ):
                    raise RuntimeError(
                        "Camera shot submitted outside the compiled order"
                    )
                active_shot = point, shot
            if message["stage"] == "shot_completed":
                if camera is not None and active_shot != (point, shot):
                    raise RuntimeError(
                        "Camera shot completed without matching submission"
                    )
                active_shot = None
                tracker.completed(point, shot)
            else:
                tracker.stage(message["stage"], point, shot)
            if camera is not None and message["stage"] in (
                "shot_submitted",
                "shot_completed",
            ):
                camera.progress(point, shot, tracker.count)
            message = read(timeout)
        return message

    expected = scheduled_calls(compiled)
    sequence = 0
    message = next_response(None)
    while message.get("event") == "host_call":
        sequence += 1
        occurrence = next(expected, None)
        if occurrence is None:
            raise RuntimeError("Unexpected extra exp.call request")
        site, point, shot = occurrence
        token = {"run_id": run_id, "sequence": sequence}
        fields = {**token, "site": site["id"], "point": point, "shot": shot}
        if any(message.get(k) != v for k, v in fields.items()):
            raise RuntimeError("Worker exp.call request differs from compiled order")
        ack = {"command": "call_result", **token}
        try:
            if tracker is None:
                invoke(site, point, shot)
            else:
                tracker.call(site, point, shot, invoke)
        except BaseException as error:
            reason = str(error)

            def abort():
                send_message(outgoing, {**ack, "ok": False, "error": reason})
                next_response(30)  # Let the worker record completed shots and close.

            run_cleanup([("abort host call", abort)], primary_error=error)
            raise
        try:
            send_message(outgoing, {**ack, "ok": True})
        except OSError as error:
            error.add_note(
                f"exp.call {site['name']} at {site['source']} "
                f"(point={point}, shot={shot}) returned. "
                "Acknowledgement interrupted; worker execution state is unknown"
            )
            raise
        message = next_response(None)
    if message.get("ok") and next(expected, None) is not None:
        raise RuntimeError("Worker omitted a scheduled exp.call")
    if message.get("ok") and camera is not None and not armed:
        raise RuntimeError("Worker completed without a camera-ready handshake")
    return message
