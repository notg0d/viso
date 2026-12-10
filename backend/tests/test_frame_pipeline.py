"""Synthetic regression checks for capture wakeups, bounded previews and thread configuration."""

import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
from threading import Event, Thread
from time import monotonic
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from backend.viso.native import Camera, DesktopOutput
from backend.viso.recognition import opencv_thread_count
import numpy as np


class ManualDevice:
    def __init__(self, clock):
        self.clock = clock
        self.frames = Queue()
        self.reading = Queue()
        self.released = Event()

    def isOpened(self):
        return True

    def read(self):
        self.reading.put(None)
        sample = self.frames.get(timeout=3)
        if sample is None:
            return False, None
        self.clock[0], level = sample
        return True, np.full((100, 120, 3), level, np.uint8)

    def release(self):
        self.released.set()


class FramePipelineTests(unittest.TestCase):
    def test_slow_preview_preserves_ordered_raw_capture_and_coalesces(self):
        clock = [100.]
        device = ManualDevice(clock)
        messages = Queue()
        camera = Camera(messages.put, notify_frames=True)
        entered, resume = Event(), Event()
        encoded = []

        def encode(ext, image, options):
            encoded.append(int(image[0, 0, 0]))
            entered.set()
            if not resume.wait(3):
                return False, None
            return True, np.array([1, 2], np.uint8)

        def advance(level):
            device.frames.put((100 + level * .075, level))
            device.reading.get(timeout=2)  # The next read proves this frame was committed.

        with patch("backend.viso.native.cv2.VideoCapture", return_value=device), \
                patch("backend.viso.native.cv2.imencode", side_effect=encode), \
                patch("backend.viso.native.monotonic", side_effect=lambda: clock[0]):
            try:
                device.frames.put((100.075, 1))
                start = camera.start(0)
                device.reading.get(timeout=2)
                device.reading.get(timeout=2)
                self.assertEqual(messages.get(timeout=2), {"event": "frames_available", "generation": start["generation"]})
                self.assertTrue(entered.wait(2))
                for level in range(2, 10):
                    advance(level)
                with self.assertRaises(Empty):
                    messages.get_nowait()
                self.assertEqual(camera.diagnostics()["buffer_overruns"], 3)
                batch = camera.take(100)
                self.assertEqual([int(frame[0, 0, 0]) for _, frame in batch], list(range(4, 10)))
                self.assertTrue(all(not frame.flags.writeable for _, frame in batch))
                advance(10)
                self.assertEqual(messages.get(timeout=2)["event"], "frames_available")
                resume.set()
                self.assertEqual([messages.get(timeout=2)["event"] for _ in range(2)], ["preview", "preview"])
                self.assertEqual(encoded, [1, 10])
            finally:
                resume.set()
                # Unblock the fake read after marking the camera stopped.
                camera.stopped.set()
                device.frames.put(None)
                try:
                    camera.stop()
                finally:
                    camera.close()
            self.assertTrue(device.released.is_set())
            self.assertIsNone(camera.latest)
            self.assertIsNone(camera.latest_preview)
            self.assertFalse(camera.preview_thread.is_alive())

    def test_camera_notices_do_not_wait_for_a_blocked_stdout(self):
        output = DesktopOutput()
        pushed = Event()
        try:
            with patch.object(output, "emit") as emit:
                entered, unblock = Event(), Event()
                received = Queue()

                def write(message):
                    entered.set()
                    if unblock.wait(2):
                        received.put(message)

                emit.side_effect = write
                output.camera_event({"event": "frames_available", "generation": 1})
                self.assertTrue(entered.wait(1))

                def push():
                    for generation in range(2, 101):
                        output.camera_event({"event": "frames_available", "generation": generation})
                    output.camera_event({"event": "camera_error", "generation": 100})
                    pushed.set()

                producer = Thread(target=push, daemon=True)
                producer.start()
                try:
                    self.assertTrue(pushed.wait(1), "Capture notices blocked behind stdout.")
                finally:
                    unblock.set()
                    producer.join(2)
                self.assertEqual([(value["event"], value["generation"]) for value in
                                  (received.get(timeout=2) for _ in range(3))],
                                 [("frames_available", 1), ("camera_error", 100), ("frames_available", 100)])
        finally:
            output.close()

    def test_signin_wait_rejects_old_frames_and_wakes_on_new_or_stopped(self):
        for action in ("new_frame", "stop", "control_revision"):
            with self.subTest(action=action):
                camera = Camera(lambda _: None, preview=False)
                now = monotonic()
                camera.latest = (now, None)
                camera.frames.append(camera.latest)
                entered, completed = Event(), Event()
                wait_impl = camera.frame_ready.wait_for

                def observed_wait(*args, **kwargs):
                    entered.set()
                    return wait_impl(*args, **kwargs)

                def wait():
                    camera.wait_for_new_frame(now, now + 2, 0)
                    completed.set()

                with patch.object(camera.frame_ready, "wait_for", side_effect=observed_wait):
                    waiter = Thread(target=wait, daemon=True)
                    waiter.start()
                    self.assertTrue(entered.wait(1))
                    with camera.frame_ready:
                        camera.frame_ready.notify_all()  # A notice alone is not evidence.
                    self.assertFalse(completed.wait(.025))
                    if action == "stop":
                        camera.stop()
                    else:
                        with camera.frame_ready:
                            if action == "new_frame":
                                camera.latest = (monotonic(), None)
                                camera.frames.append(camera.latest)
                            else:
                                camera.control_revision += 1
                            camera.frame_ready.notify_all()
                    self.assertTrue(completed.wait(.5))
                    waiter.join(1)
                    camera.stop()

    def test_signin_wait_does_not_extend_the_attempt_deadline(self):
        camera = Camera(lambda _: None, preview=False)
        now = monotonic()
        camera.latest = (now, None)
        camera.wait_for_new_frame(now, now + .025, 0)
        self.assertGreaterEqual(monotonic() - now, .02)
        self.assertLess(monotonic() - now, .5)

    def test_thread_override_invalid_values_fall_back_to_four(self):
        for value, expected in (("", 4), ("6", 6), ("8", 8), ("9", 4), ("0", 4), ("invalid", 4)):
            with self.subTest(value=value), \
                    patch("backend.viso.recognition.os.process_cpu_count", return_value=8, create=True), \
                    patch.dict(os.environ, VISO_OPENCV_THREADS=value):
                self.assertEqual(opencv_thread_count(), expected)

    def test_worker_reports_configured_thread_count_without_camera_access(self):
        result = subprocess.run([sys.executable, "-I", "-B", "-u", str(ROOT / "backend" / "run_native.py"), "--ephemeral"],
                                input='{"id":1,"command":"diagnostics"}\n', capture_output=True, text=True,
                                encoding="utf-8", env=dict(os.environ, VISO_OPENCV_THREADS="1"), timeout=20, check=True)
        diagnostic = next(event["result"] for event in map(json.loads, result.stdout.splitlines()) if event.get("id") == 1)
        self.assertEqual(diagnostic["runtime"]["opencv_threads"], 1)
        self.assertFalse(diagnostic["camera"]["running"])
        self.assertIsNone(diagnostic["camera"]["attempt_timing_ms"])


if __name__ == "__main__":
    unittest.main()
