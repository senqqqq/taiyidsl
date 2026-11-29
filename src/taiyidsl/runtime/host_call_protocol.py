"""Host callbacks and one-way progress events on the worker's command pipes."""

import json

from ..host_calls import scheduled_calls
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


def receive_run(run_id, compiled, invoke, read, outgoing, tracker=None):
    def next_response(timeout):
        message = read(timeout)
        while message.get("event") == "progress":
            if tracker is None or message.get("run_id") != run_id:
                raise RuntimeError("Unexpected worker progress event")
            point, shot = message["point"], message["shot"]
            if message["stage"] == "shot_completed":
                tracker.completed(point, shot)
            else:
                tracker.stage(message["stage"], point, shot)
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
    return message
