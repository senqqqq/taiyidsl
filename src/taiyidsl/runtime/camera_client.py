"""Run-scoped image_cap control. Network activity stays outside the shot loop."""

import json
import math
import os
import secrets
import threading
import time
from collections.abc import Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

from .._artifact_io import atomic_json, canonical_bytes
from .camera_binding import CAMERA_FAULT, CAMERA_PERMIT


class ImageCapClient:
    """HTTP client for one image_cap service. Durations are in seconds."""

    _key = None

    def __init__(self, url, *, token=None, timeout=5.0, finish_timeout=300.0):
        base = urlsplit(url)
        if base.scheme not in ("http", "https") or not base.hostname:
            raise ValueError("Expected an http(s) image_cap URL")
        if base.username or base.password or base.query or base.fragment:
            raise ValueError("Use token= for image_cap credentials")
        if not all(math.isfinite(t) and t > 0 for t in (timeout, finish_timeout)):
            raise ValueError("Camera timeouts must be finite and positive")
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self.finish_timeout = finish_timeout

    @classmethod
    def local_service(cls):
        """Use the same endpoint/token as the local QuestMOT follow GUI."""
        return cls(
            os.getenv("QUEST_DSL_URL", "http://127.0.0.1:8765"),
            token=os.getenv("IMAGE_CAP_TOKEN"),
            timeout=30.0,
        )

    def _request(self, run_id, action, payload=None):
        route = f"{self.url}/v1/runs/{quote(run_id, safe='')}/{action}"
        result = self._exchange(route, action, payload)
        if result.get("run_id") != run_id:
            raise RuntimeError(f"image_cap {action} returned a different run identity")
        return result

    def _exchange(self, route, action, payload):
        headers = {"Accept": "application/json"}
        if self._key is not None:
            headers["X-QuestMOT-Session"] = self._key
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        data = None
        if payload is not None:
            data = canonical_bytes(payload)
            headers["Content-Type"] = "application/json"
        request = Request(route, data=data, headers=headers)
        timeout = self.finish_timeout if action in ("finish", "abort") else self.timeout
        try:
            with urlopen(request, timeout=timeout) as response:
                result = json.load(response)
        except HTTPError as error:
            detail = error.read(2048).decode("utf-8", errors="replace")
            raise RuntimeError(
                f"image_cap {action} HTTP {error.code}: {detail}"
            ) from error
        except (URLError, OSError, ValueError) as error:
            raise RuntimeError(f"image_cap {action}: {error}") from error
        if not isinstance(result, dict):
            raise RuntimeError(f"image_cap {action} returned no object")
        return result

    def prepare(self, run_id, plan):
        return self._request(run_id, "prepare", {"plan": plan})

    def arm(self, run_id):
        return self._request(run_id, "arm", {})

    def status(self, run_id):
        """Read run state and counters, including after reconnecting."""
        return self._request(run_id, "status")

    def progress(self, run_id, snapshot):
        return self._request(run_id, "progress", {"snapshot": snapshot})

    def finish(self, run_id):
        return self._request(run_id, "finish", {})

    def abort(self, run_id, reason):
        return self._request(run_id, "abort", {"reason": str(reason)})


class ConnectedCamera(ImageCapClient):
    """A session-owned binding. Holding it keeps the device open, not armed."""

    def __init__(self, owner, name, client):
        super().__init__(
            client.url,
            token=client.token,
            timeout=client.timeout,
            finish_timeout=client.finish_timeout,
        )
        self.name, self._owner = name, owner
        self._key = secrets.token_hex(32)
        self._stop = threading.Event()
        self._thread = None
        self._fault = None
        self.readback = None

    def _command(self, action, payload, expected):
        reply = self._exchange(f"{self.url}/v1/camera/{action}", action, payload)
        if reply.get("status") != expected:
            raise RuntimeError(f"Camera {action} did not confirm {expected}")
        return reply

    def _open(self, profile):
        reply = self._command(
            "connect", {"camera": self.name, "profile": profile}, "connected"
        )
        self.readback = reply.get("readback")
        interval = reply.get("heartbeat_s")
        if (
            reply.get("camera") != self.name
            or not isinstance(self.readback, dict)
            or not self.readback
            or type(interval) not in (float, int)
            or not math.isfinite(interval)
            or interval <= 0
        ):
            raise RuntimeError("Invalid camera session connection readback")

        def renew():
            while not self._stop.wait(interval):
                try:
                    self._command("heartbeat", {}, "connected")
                except Exception as error:
                    self._fault = str(error)
                    return

        self._thread = threading.Thread(
            target=renew, name="QuestMOT session", daemon=True
        )
        self._thread.start()

    def prepare(self, run_id, plan):
        if self._stop.is_set() or self._fault:
            raise RuntimeError(
                f"Camera session is no longer usable: {self._fault or 'closed'}"
            )
        reply = super().prepare(run_id, plan)
        if reply.get("status") == "prepared":
            self.readback = reply["readback"]
        return reply

    def disconnect(self):
        """Release only this session's camera, without closing the ARTIQ worker."""
        self._owner._disconnect_camera(self)

    def _close(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
        self._command("disconnect", {}, "disconnected")


class CameraRun:
    """Own one run's ready barrier, asynchronous health polling and final receipt."""

    def __init__(self, compiled, cameras, run_id, directory):
        names = set(compiled.metadata.get("camera_plans", {}))
        if (
            not isinstance(cameras, Mapping)
            or len(cameras) != 1
            or set(cameras) != names
        ):
            raise ValueError(
                "Bind exactly the single camera declared by the compiled plan"
            )
        name, self.client = next(iter(cameras.items()))
        self.run_id = run_id
        self.plan = {**compiled.camera_plan(name), "compiled_sha256": compiled.sha256}
        self.fault_path = directory / CAMERA_FAULT
        self.permit_path = directory / CAMERA_PERMIT
        # One check can include both status and a progress HTTP exchange.
        self.lease_s = max(3.0, 2 * getattr(self.client, "timeout", 5.0) + 2.0)
        self.quit = threading.Event()
        self.thread = None
        self.lock = threading.Lock()
        self.latest = {
            "point": None,
            "shot": None,
            "completed_shots": 0,
            "total_shots": self.plan["total_shots"],
        }
        self.sent = None
        self.fault = None
        self.terminal = None

    def _expect(self, reply, expected):
        if reply.get("run_id") != self.run_id or reply.get("status") != expected:
            detail = reply.get("error") or reply.get("status")
            raise RuntimeError(
                f"Expected camera {expected} for {self.run_id}: {detail}"
            )
        return reply

    def prepare(self):
        self._expect(self.client.prepare(self.run_id, self.plan), "prepared")
        self._start_monitor("prepared")

    def arm(self):
        # Finish any in-flight prepared heartbeat before the service changes state.
        self._stop_monitor()
        if self.fault is not None:
            raise RuntimeError(self.fault)
        reply = self._expect(self.client.arm(self.run_id), "armed")
        if not isinstance(reply.get("readback"), dict) or not reply["readback"]:
            raise RuntimeError("Camera armed without configuration readback")
        atomic_json(self.permit_path, {"run_id": self.run_id, "lease_s": self.lease_s})
        self._start_monitor("armed")

    def _start_monitor(self, state):
        self.quit.clear()
        self.thread = threading.Thread(
            target=self._monitor, args=(state,), name="image-cap-health", daemon=True
        )
        self.thread.start()

    def progress(self, point, shot, completed_count):
        # The worker reader never waits for the network or the GUI.
        with self.lock:
            self.latest = {
                "point": point,
                "shot": shot,
                "completed_shots": completed_count,
                "total_shots": self.plan["total_shots"],
            }

    def _publish_progress(self, *, heartbeat=False, state="armed"):
        with self.lock:
            newest = self.latest
        if heartbeat or self.sent != newest:
            reply = self.client.progress(self.run_id, newest)
            self._expect(reply, state)
            self.sent = newest

    def _monitor(self, state):
        refresh_at = time.monotonic() + 1.0
        try:
            if state == "prepared":
                while not self.quit.wait(1.0):
                    self._publish_progress(heartbeat=True, state=state)
                return
            while not self.quit.wait(0.05):
                self._expect(self.client.status(self.run_id), "armed")
                now = time.monotonic()
                renew = now >= refresh_at
                self._publish_progress(heartbeat=renew)
                if renew:
                    # Renew locally only after the owner's heartbeat succeeded.
                    os.utime(self.permit_path)
                    refresh_at = time.monotonic() + 1.0
        except Exception as exc:
            self.fault = str(exc)
            try:
                atomic_json(
                    self.fault_path, {"run_id": self.run_id, "error": self.fault}
                )
            except OSError as write_error:
                self.fault += f"; cannot save camera fault: {write_error}"
            finally:
                self._revoke_permit()

    def _revoke_permit(self):
        try:
            self.permit_path.unlink(missing_ok=True)
        except OSError as exc:
            # Even if the directory has become read-only, a stopped monitor
            # cannot renew the permit, so the worker will enforce its expiry.
            if self.fault is None:
                self.fault = f"Cannot revoke camera permit: {exc}"

    def _stop_monitor(self):
        self.quit.set()
        if self.thread:
            self.thread.join()
        self._revoke_permit()

    def finish(self):
        self._stop_monitor()
        if self.fault is not None:
            raise RuntimeError(self.fault)
        self._publish_progress()
        result = self.client.finish(self.run_id)
        if result.get("run_id") == self.run_id and result.get("status") in (
            "failed",
            "aborted",
        ):
            self.terminal = result
        self._confirm_archive(result)
        self.terminal = result
        return result

    def _confirm_archive(self, result):
        self._expect(result, "complete")
        for actual, expected in (
            ("received_frames", "total_frames"),
            ("saved_images", "total_images"),
            ("clear_frames", "total_clear"),
        ):
            if result.get(actual) != self.plan[expected]:
                raise RuntimeError(f"Camera receipt {actual} differs from {expected}")
        if not result.get("manifest") or result.get("uncertain_from") is not None:
            raise RuntimeError("Camera did not confirm a complete, unambiguous archive")

    def abort(self, reason):
        self._stop_monitor()
        if self.terminal is not None:
            return self.terminal
        try:
            result = self.client.abort(self.run_id, str(reason))
            if result.get("run_id") != self.run_id or result.get("status") not in (
                "failed",
                "aborted",
                "complete",
            ):
                raise RuntimeError("Camera abort returned no terminal receipt")
            if result["status"] == "complete":
                try:
                    self._confirm_archive(result)
                except RuntimeError as exc:
                    return {
                        "run_id": self.run_id,
                        "status": "failed",
                        "error": str(exc),
                        "service_receipt": result,
                    }
        except Exception as exc:
            return {
                "run_id": self.run_id,
                "status": "unknown",
                "error": str(exc),
                "cause": str(reason),
            }
        return result
