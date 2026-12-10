"""Private, line-delimited JSON child process for the native Windows application.

The desktop owns these pipes. No socket, HTTP host, or browser is involved.
Camera capture has its own clock/thread so inference cannot swallow a short blink.
"""

import argparse
import base64
from collections import deque
from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path
import struct
import sys
import threading
from time import monotonic

import cv2
import numpy as np

from .recognition import FaceEngine, MODEL_ID
from .service import ApiError, SandboxService
from .sessions import ATTEMPT_TIMEOUT
from .storage import ProfileStore
from .lighting import ExposureTuner, measure_lighting

ROOT = Path(__file__).resolve().parents[2]


class Camera:
    START_TIMEOUT = 12
    STOP_TIMEOUT = 3
    FIRST_FRAME_READS = 3
    MAX_SAMPLE_AGE = .7

    def __init__(self, emit, preview=True, notify_frames=False):
        self.emit = emit
        self.preview = preview
        self.notify_frames = notify_frames
        self.lock = threading.Lock()
        self.frame_ready = threading.Condition(self.lock)
        self.frames = deque(maxlen=6)
        self.latest = None
        self.latest_preview = None
        self.preview_wakeup = threading.Event()
        self.preview_shutdown = threading.Event()
        self.preview_thread = None
        self.error = None
        self.stopped = threading.Event()
        self.thread = None
        self.generation = 0
        self.details = {}
        self.sample_times = deque(maxlen=40)
        self.unreleased_device = None
        self.control_revision = 0
        self.buffer_overruns = 0

    def _start_preview(self):
        if self.preview_thread is None and self.preview:
            self.preview_thread = threading.Thread(target=self._preview_loop, name="viso-preview", daemon=True)
            self.preview_thread.start()

    def _preview_loop(self):
        """Encode only the newest preview away from the time-sensitive capture loop."""
        while True:
            self.preview_wakeup.wait()
            self.preview_wakeup.clear()
            with self.lock:
                preview = self.latest_preview
                self.latest_preview = None
            if self.preview_shutdown.is_set():
                return
            if preview is None:
                continue
            try:
                self._encode_preview(*preview)
            except (cv2.error, OSError):
                # Display work is optional. An encoder or pipe failure cannot
                # cancel the camera or change any recognition evidence.
                pass
            finally:
                del preview

    def _encode_preview(self, image, lighting, exposure, generation):
        if max(image.shape[:2]) > 720:
            scale = 720 / max(image.shape[:2])
            image = cv2.resize(image, (round(image.shape[1] * scale), round(image.shape[0] * scale)))
        ok, jpeg = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 80])
        if (ok and not self.preview_shutdown.is_set() and generation == self.generation
                and not self.stopped.is_set()):
            self.emit({"event": "preview", "image": base64.b64encode(jpeg).decode("ascii"),
                       "generation": generation, "lighting": lighting, "exposure": exposure})

    def close(self):
        self.preview_shutdown.set()
        with self.lock:
            self.latest_preview = None
        self.preview_wakeup.set()
        if self.preview_thread is not None:
            self.preview_thread.join(timeout=self.STOP_TIMEOUT)

    def evidence_revision(self):
        with self.lock:
            return self.control_revision

    @staticmethod
    def valid_frame(image):
        return (isinstance(image, np.ndarray) and image.dtype == np.uint8
                and image.ndim == 3 and image.shape[2] == 3 and image.size > 0)

    def diagnostics(self):
        # An allowlisted snapshot only: never images, device names/paths, raw
        # driver exceptions, profile metadata, identity/eye scores or credentials.
        now = monotonic()
        with self.lock:
            result = dict(self.details)
            if result.get("lighting") is not None:
                result["lighting"] = dict(result["lighting"])
            result["attempts"] = [dict(attempt) for attempt in self.details.get("attempts", [])]
            latest = self.latest
            times = list(self.sample_times)
            result["buffered_frames"] = len(self.frames)
            result["buffer_overruns"] = self.buffer_overruns
        active = self.thread is not None and self.thread.is_alive()
        result.update(running=active and latest is not None and not self.stopped.is_set() and not self.error,
                      driver_active=active, stop_requested=self.stopped.is_set(),
                      frame_age_ms=round(max(0, now - latest[0]) * 1000, 1) if latest else None,
                      capture_hz=round((len(times) - 1) / (times[-1] - times[0]), 1)
                      if len(times) > 1 and times[-1] > times[0] else None)
        return result

    def start(self, index, exposure_assist=False):
        if type(exposure_assist) is not bool:
            raise ApiError("Exposure assistance must be on or off.")
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index <= 32:
            raise ApiError("Choose an available camera.")
        self.stop()
        self._start_preview()
        started = monotonic()
        deadline = started + self.START_TIMEOUT
        with self.lock:
            self.error = None
            self.generation += 1
            generation = self.generation
            self.stopped.clear()
            self.sample_times.clear()
            self.buffer_overruns = 0
            self.details = {"index": index, "backend": None, "width": None, "height": None,
                            "startup_ms": None, "failure": None, "attempts": [],
                            "exposure": "off", "lighting": None}
        opened = threading.Event()
        startup_complete = False

        def capture():
            nonlocal startup_complete
            device = None
            tuner = None

            def interrupted():
                if self.stopped.is_set():
                    raise ApiError("Camera startup canceled.")
                if monotonic() >= deadline:
                    raise ApiError("The camera took too long to open. Check Windows camera permissions.")

            def release_device():
                nonlocal device
                if device is not None:
                    # A failed/blocked release must not lead to a second owner.
                    current = device
                    device = None
                    try:
                        if tuner is not None:
                            tuner.restore()
                            with self.lock:
                                self.details["exposure"] = tuner.state
                        current.release()
                    except Exception:
                        self.unreleased_device = current
                        with self.lock:
                            self.details["failure"] = "release_failed"
                        raise ApiError("Camera driver did not release the device. Close Viso and restart the camera.")

            try:
                # OpenCV 4.13's DirectShow constructor negotiates size before
                # starting the graph. Setting size/FPS after open restarts the
                # driver twice; use its negotiated cadence and timestamp every
                # frame instead of forcing a nominal 30 fps.
                # Some drivers reject open-time parameters or open a handle but
                # never supply frames. Try defaults, then Media Foundation, once
                # each and serially, within the SAME startup deadline. CAP_ANY
                # would repeat an unspecified backend and is deliberately absent.
                candidates = [("DirectShow", cv2.CAP_DSHOW, "negotiated", [
                    cv2.CAP_PROP_FRAME_WIDTH, 960, cv2.CAP_PROP_FRAME_HEIGHT, 720]),
                    ("DirectShow", cv2.CAP_DSHOW, "default", None),
                    ("Media Foundation", cv2.CAP_MSMF, "default", None)]
                image = None
                for backend, api, configuration, parameters in candidates:
                    interrupted()
                    attempt_started = monotonic()
                    attempt = {"backend": backend, "configuration": configuration, "outcome": "opening"}
                    with self.lock:
                        self.details["attempts"].append(attempt)
                    outcome = "driver_error"
                    try:
                        device = cv2.VideoCapture(index, api, parameters) if parameters else cv2.VideoCapture(index, api)
                        interrupted()
                        outcome = "not_opened"
                        if device.isOpened():
                            outcome = "no_frame"
                            for _ in range(self.FIRST_FRAME_READS):
                                interrupted()
                                ok, candidate = device.read()
                                interrupted()
                                if ok and self.valid_frame(candidate):
                                    image = candidate
                                    outcome = "opened"
                                    break
                    except ApiError:
                        outcome = "stopped" if self.stopped.is_set() else "timeout"
                        raise
                    except Exception:
                        outcome = "driver_error"
                    finally:
                        with self.lock:
                            attempt.update(outcome=outcome, elapsed_ms=round((monotonic() - attempt_started) * 1000, 1))
                        if outcome != "opened":
                            release_device()
                    if image is not None:
                        with self.lock:
                            self.details["backend"] = backend
                        break
                if image is None:
                    raise ApiError("Camera unavailable. Close other camera apps, check Windows desktop-app camera permissions, and choose the device in Settings.")
                tuner = ExposureTuner(device, backend, exposure_assist, monotonic())
                last_preview = last_sample = last_lighting = 0
                lighting = None
                while not self.stopped.is_set():
                    if image is None:
                        ok, image = device.read()
                        if not ok or not self.valid_frame(image):
                            raise ApiError("The camera disconnected or stopped providing frames. Reconnect it and start a new test.")
                    if self.stopped.is_set():
                        break
                    now = monotonic()
                    if not startup_complete:
                        interrupted()
                    # Calibrate only before exposing the first evidence frame.
                    # No exposure increases occur during enrollment/blink prompts.
                    if lighting is None or now - last_lighting >= .2 or not tuner.ready:
                        lighting = measure_lighting(image)
                        last_lighting = now
                    if tuner.update(now, lighting):
                        with self.frame_ready:
                            self.control_revision += 1
                            self.latest = None
                            self.frames.clear()
                            self.latest_preview = None
                            self.frame_ready.notify_all()
                    with self.lock:
                        self.details.update(lighting=lighting, exposure=tuner.state)
                    if not tuner.ready or now < tuner.settling_until:
                        image = None
                        continue
                    # Keep each 30 fps frame: a 35 ms gate would halve a webcam's
                    # evidence rate to 15 fps and could miss brief blinks.
                    if now - last_sample < .025:
                        image = None
                        continue
                    last_sample = now
                    height, width = image.shape[:2]
                    if max(height, width) > 960:
                        image = cv2.resize(image, (round(width * 960 / max(height, width)), round(height * 960 / max(height, width))))
                    # Recognition owns raw, immutable samples. JPEG is only a UI
                    # transport, never an intermediate inference representation.
                    image.setflags(write=False)
                    enqueue_preview = False
                    with self.frame_ready:
                        if self.stopped.is_set():
                            break
                        notify_frames = self.notify_frames and not self.frames
                        if len(self.frames) == self.frames.maxlen:
                            self.buffer_overruns += 1
                        self.latest = (now, image)
                        self.frames.append(self.latest)
                        self.frame_ready.notify()
                        self.sample_times.append(now)
                        self.details.update(width=width, height=height)
                        if not startup_complete:
                            self.details["startup_ms"] = round((now - started) * 1000, 1)
                        if self.preview and now - last_preview >= 1 / 15:
                            last_preview = now
                            self.latest_preview = (image, lighting, tuner.state, generation)
                            enqueue_preview = True
                    startup_complete = True
                    opened.set()
                    if notify_frames:
                        self.emit({"event": "frames_available", "generation": generation})
                    if enqueue_preview:
                        self.preview_wakeup.set()
                    image = None
            except Exception as error:
                if not self.stopped.is_set():
                    with self.frame_ready:
                        self.error = error.message if isinstance(error, ApiError) else "Camera driver failed. Close Viso and restart the camera."
                        if self.details["failure"] != "release_failed":
                            self.details["failure"] = "capture_failed" if startup_complete else "startup_failed"
                        self.latest = None
                        self.frames.clear()
                        self.latest_preview = None
                        self.frame_ready.notify_all()
                    self.emit({"event": "camera_error", "message": self.error, "generation": generation})
            finally:
                try:
                    release_device()
                except Exception:
                    # Retire this Camera, even if a failed release killed its
                    # thread. Reusing it cannot safely establish sole ownership.
                    with self.frame_ready:
                        self.error = "Camera driver did not release the device. Close Viso and restart the camera."
                        self.details["failure"] = "release_failed"
                        self.latest = None
                        self.frames.clear()
                        self.latest_preview = None
                        self.frame_ready.notify_all()
                finally:
                    opened.set()

        self.thread = threading.Thread(target=capture, name="viso-camera", daemon=True)
        self.thread.start()
        if not opened.wait(max(0, deadline - monotonic())):
            with self.lock:
                self.details["failure"] = "startup_timeout"
            self.stop()
            raise ApiError("The camera took too long to open. Check Windows camera permissions.")
        if self.error:
            raise ApiError(self.error)
        if self.stopped.is_set() or not startup_complete:
            raise ApiError("Camera startup canceled.")
        return {"running": True, "generation": generation, "backend": self.details["backend"],
                "startup_ms": self.details["startup_ms"], "lighting": self.details["lighting"],
                "exposure": self.details["exposure"]}

    def stop(self):
        # Drop retained camera images immediately, even if a driver blocks join.
        with self.frame_ready:
            self.stopped.set()
            self.latest = None
            self.frames.clear()
            self.latest_preview = None
            self.frame_ready.notify_all()
        if self.thread is not None:
            self.thread.join(timeout=self.STOP_TIMEOUT)
            if self.thread.is_alive():
                # Never reopen another device while a stuck driver still owns it.
                raise ApiError("Camera driver did not stop. Close Viso and restart the camera.")
        self.thread = None
        with self.lock:
            self.latest = None
            self.frames.clear()
            self.latest_preview = None
            release_failed = self.details.get("failure") == "release_failed"
        if release_failed:
            raise ApiError("Camera driver did not release the device. Close Viso and restart the camera.")

    def discard(self):
        with self.lock:
            self.frames.clear()

    def wait_for_new_frame(self, after, deadline, revision):
        """Wait until the next tick can make progress or must check for a fault."""
        with self.frame_ready:
            now = monotonic()
            fresh_until = self.latest[0] + self.MAX_SAMPLE_AGE if self.latest is not None else now
            self.frame_ready.wait_for(
                lambda: self.stopped.is_set() or self.error is not None or self.control_revision != revision
                or bool(self.frames and self.frames[-1][0] > after),
                timeout=max(0, min(fresh_until, deadline) - now),
            )

    def frame(self):
        return self.sample()[1]

    def sample(self, *, drain=False):
        # Enrollment uses only the newest frame and rearms its desktop notice
        # atomically. Unlock drains the original ordered batch with take().
        with self.lock:
            latest = self.latest
            if drain:
                self.frames.clear()
            if self.error:
                raise ApiError(self.error)
        if latest is None or monotonic() - latest[0] > self.MAX_SAMPLE_AGE:
            raise ApiError("No fresh camera frame. Start your camera again.")
        return latest

    def take(self, after):
        now = monotonic()
        with self.lock:
            if self.error:
                raise ApiError(self.error)
            frames = [frame for frame in self.frames if frame[0] > after and now - frame[0] < .45]
            self.frames.clear()
        return frames


class NativeHost:
    def __init__(self, service, camera):
        self.service = service
        self.camera = camera
        self.enrollment_id = None
        self.attempt_id = None
        self.capture_after = 0
        self.awaiting_prompt = False
        self.attempt_revision = None
        self.attempt_timing = None

    def cancel(self):
        if self.enrollment_id and self.service.enrollment is not None:
            self.service.dispatch("DELETE", "/api/enrollments/" + self.enrollment_id)
        if self.attempt_id in self.service.attempts:
            self.service.dispatch("DELETE", "/api/attempts/" + self.attempt_id)
        self.enrollment_id = self.attempt_id = None
        self.attempt_revision = None
        self.awaiting_prompt = False
        self.camera.discard()

    def require_attempt_revision(self):
        # Capture can roll controls back while inference owns a batch. Never
        # bridge eye calibration or a completed blink across that discontinuity.
        if self.camera.evidence_revision() != self.attempt_revision:
            self.cancel()
            raise ApiError("Camera exposure changed. Start a new scan for a fresh blink challenge.", 409)

    def wait_for_attempt_frame(self):
        attempt = self.service.attempts[self.attempt_id]
        self.camera.wait_for_new_frame(self.capture_after, attempt.started_at + ATTEMPT_TIMEOUT,
                                       self.attempt_revision)

    def mark_attempt_time(self, stage, at):
        attempt = self.service.attempts[self.attempt_id]
        self.attempt_timing.setdefault(stage, round((at - attempt.started_at) * 1000, 1))

    def handle(self, command, data):
        dispatch = self.service.dispatch
        if command == "diagnostics":
            try:
                mediapipe_version = version("mediapipe")
            except PackageNotFoundError:
                mediapipe_version = None
            camera = self.camera.diagnostics()
            camera["attempt_timing_ms"] = dict(self.attempt_timing) if self.attempt_timing is not None else None
            return {"schema": 1, "runtime": {"python": ".".join(map(str, sys.version_info[:3])),
                     "bits": struct.calcsize("P") * 8, "isolated": bool(sys.flags.isolated),
                     "numpy": np.__version__, "opencv": cv2.__version__, "opencv_threads": cv2.getNumThreads(),
                     "mediapipe": mediapipe_version},
                     "engine": {"ready": self.service.engine is not None, "loading": self.service.engine_loading,
                                "model": MODEL_ID}, "storage": self.service.store.label,
                     "storage_error": bool(self.service.store.error), "camera": camera}
        if command == "status":
            result = dispatch("GET", "/api/status")
            result.pop("token", None)
            return result
        if command == "camera.start":
            self.cancel()
            assist = data.get("exposure_assist", False)
            if type(assist) is not bool:
                raise ApiError("Exposure assistance must be on or off.")
            return self.camera.start(data.get("index", 0), assist)
        if command == "camera.stop":
            self.cancel()
            self.camera.stop()
            return {"running": False}
        if command == "cancel":
            self.cancel()
            return {"state": "locked"}
        if command == "profile.delete":
            self.cancel()
            return dispatch("DELETE", "/api/profile")
        if command == "enrollment.start":
            self.camera.frame()
            self.cancel()
            result = dispatch("POST", "/api/enrollments", data)
            self.enrollment_id = result["id"]
            self.capture_after = 0
            return {"enrollment": result}
        if command == "enrollment.tick":
            if not self.enrollment_id:
                raise ApiError("Start enrollment first.")
            captured, image = self.camera.sample(drain=True)
            if captured <= self.capture_after:
                return {"enrollment": self.service.enrollment.public()}
            self.capture_after = captured
            return dispatch("POST", "/api/enrollments/" + self.enrollment_id + "/frame", {"image": image})
        if command == "enrollment.finish":
            if not self.enrollment_id:
                raise ApiError("Start enrollment first.")
            result = dispatch("POST", "/api/enrollments/" + self.enrollment_id + "/finish")
            self.enrollment_id = None
            return result
        if command == "attempt.start":
            self.camera.frame()
            self.cancel()
            result = dispatch("POST", "/api/attempts", {"source": "camera", "threshold": data.get("threshold", .55)})
            self.attempt_id = result["id"]
            self.attempt_revision = self.camera.evidence_revision()
            self.attempt_timing = {}
            self.capture_after = self.service.attempts[self.attempt_id].started_at
            self.camera.discard()
            return {"attempt": result}
        if command == "attempt.ack":
            self.require_attempt_revision()
            # Called only after the native UI has presented the new prompt.
            # Discard frames captured before that point, including in-flight ones.
            self.capture_after = monotonic()
            if self.awaiting_prompt:
                self.mark_attempt_time("first_prompt_ack", self.capture_after)
            self.camera.discard()
            self.awaiting_prompt = False
            return {"acknowledged": True}
        if command == "attempt.tick":
            if not self.attempt_id or self.attempt_id not in self.service.attempts:
                raise ApiError("Start an unlock test first.")
            self.require_attempt_revision()
            attempt = self.service.attempts[self.attempt_id]
            now = monotonic()
            if now - attempt.started_at > ATTEMPT_TIMEOUT:
                self.mark_attempt_time("result", now)
                return {"attempt": attempt.observe(None, now=now)}
            if self.awaiting_prompt:
                return {"attempt": attempt.public(), "prompt_pending": True}
            samples = self.camera.take(self.capture_after)
            if not samples:
                self.camera.frame()  # Detect a stopped/disconnected camera.
                return {"attempt": attempt.public()}
            self.mark_attempt_time("first_frame", samples[0][0])
            challenge = attempt.challenge
            result = dispatch("POST", "/api/attempts/" + self.attempt_id + "/frames", {"frames": [
                {"offset_ms": (captured - attempt.started_at) * 1000, "image": image}
                for captured, image in samples
            ]})
            self.require_attempt_revision()
            self.capture_after = samples[-1][0]
            if attempt.challenge != challenge:
                self.awaiting_prompt = True
                self.mark_attempt_time("first_prompt", monotonic())
                result["prompt_pending"] = True
            if result["attempt"]["state"] != "scanning":
                self.mark_attempt_time("result", monotonic())
            return result
        if command == "analyze":
            return dispatch("POST", "/api/analyze", {"image": data.get("image") or self.camera.frame()})
        if command == "image.enroll":
            self.cancel()
            return dispatch("POST", "/api/enroll", {"name": data.get("name"), "source": "image", "images": data.get("images")})
        if command == "image.test":
            self.cancel()
            result = dispatch("POST", "/api/attempts", {"source": "image", "threshold": data.get("threshold", .55)})
            try:
                return dispatch("POST", "/api/attempts/" + result["id"] + "/frame", {"image": data.get("image")})
            finally:
                dispatch("DELETE", "/api/attempts/" + result["id"])
        raise ApiError("Unknown desktop command.", 404)


class DesktopOutput:
    """Coalesce capture notices without writing stdout on the capture thread."""

    def __init__(self):
        self.write_lock = threading.Lock()
        self.available = threading.Condition()
        self.notices = {}
        self.closed = False
        self.sender = threading.Thread(target=self._send_notices, name="viso-notices", daemon=True)
        self.sender.start()

    def emit(self, message):
        line = json.dumps(message, ensure_ascii=True, allow_nan=False)
        with self.write_lock:
            print(line, flush=True)

    def camera_event(self, message):
        kind = message["event"]
        if kind == "preview":
            # The encoder owns this call. Drop optional JPEGs rather than wait
            # behind a control write. The actual pipe still has one writer at a time.
            line = json.dumps(message, ensure_ascii=True, allow_nan=False)
            if self.write_lock.acquire(blocking=False):
                try:
                    print(line, flush=True)
                finally:
                    self.write_lock.release()
        else:
            with self.available:
                if not self.closed:
                    self.notices[kind] = message
                    self.available.notify()

    def _send_notices(self):
        while True:
            with self.available:
                self.available.wait_for(lambda: self.closed or self.notices)
                if self.closed:
                    return
                kind = "camera_error" if "camera_error" in self.notices else "frames_available"
                message = self.notices.pop(kind)
            try:
                self.emit(message)
            except OSError:
                return  # The desktop has closed its end of the pipe.

    def close(self):
        with self.available:
            self.closed = True
            self.notices.clear()
            self.available.notify()
        self.sender.join(timeout=Camera.STOP_TIMEOUT)


def main():
    parser = argparse.ArgumentParser(description="Viso native recognition worker")
    parser.add_argument("--ephemeral", action="store_true")
    parser.add_argument("--data-dir", type=Path, default=ROOT / ".viso")
    args = parser.parse_args()
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    output = DesktopOutput()
    emit = output.emit
    camera = Camera(output.camera_event, notify_frames=True)
    service = SandboxService(None, ProfileStore(args.data_dir, args.ephemeral), "Loading recognition models…")
    service.engine_loading = True
    host = NativeHost(service, camera)
    emit({"event": "ready"})

    def load_models():
        engine = None
        error = None
        try:
            engine = FaceEngine(ROOT / "models")
        except Exception as failure:
            error = str(failure)
        with service.lock:
            service.engine, service.engine_error = engine, error
            service.engine_loading = False
        emit({"event": "engine_ready"})

    loader = threading.Thread(target=load_models, name="viso-models")
    loader.start()
    try:
        while True:
            line = sys.stdin.readline(16_000_001)
            if not line:
                break
            if len(line) > 16_000_000:
                break
            request = {}
            try:
                request = json.loads(line)
                if not isinstance(request, dict) or not isinstance(request.get("data", {}), dict):
                    raise ValueError("Expected a request object.")
                if request.get("command") == "shutdown":
                    break
                result = host.handle(request.get("command"), request.get("data", {}))
                emit({"id": request.get("id"), "result": result})
            except (ApiError, ValueError, TypeError, OSError) as error:
                emit({"id": request.get("id") if isinstance(request, dict) else None, "error": str(error) if not isinstance(error, ApiError) else error.message})
            except Exception as error:
                print("[Viso native] " + type(error).__name__ + ": " + str(error), file=sys.stderr)
                emit({"id": request.get("id"), "error": "The recognition engine could not complete this request."})
    finally:
        try:
            host.cancel()
            camera.stop()
        finally:
            try:
                camera.close()
                loader.join()
                if service.engine is not None:
                    service.engine.close()
            finally:
                output.close()


if __name__ == "__main__":
    main()
