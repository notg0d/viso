"""Measure queue delay only: a synthetic 30 FPS driver, no inference or physical camera."""

import json
import math
from pathlib import Path
from statistics import median
import sys
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.viso.native import Camera
import numpy as np


class Driver:
    def __init__(self):
        self.blank = np.zeros((100, 120, 3), np.uint8)
        self.next_frame = monotonic()

    def isOpened(self):
        return True

    def read(self):
        sleep(max(0, self.next_frame - monotonic()))
        self.next_frame += 1 / 30
        return True, self.blank

    def release(self):
        pass


def measure(mode, count):
    available = Event()

    def notify(message):
        if message["event"] == "frames_available":
            available.set()

    camera = Camera(notify, preview=False, notify_frames=mode == "desktop_ready")
    with patch("backend.viso.native.cv2.VideoCapture", return_value=Driver()):
        try:
            camera.start(0)
            camera.discard()
            start = monotonic()
            after = start
            deadline = start + 10
            ages = []
            while len(ages) < count and monotonic() < deadline:
                if mode == "desktop_ready":
                    available.wait(.7)
                    available.clear()
                elif mode == "signin_ready":
                    camera.wait_for_new_frame(after, deadline, 0)
                else:
                    sleep(.066 if mode == "desktop_poll_66ms" else .025)
                batch = camera.take(after)
                if batch:
                    now = monotonic()
                    ages.extend((now - timestamp) * 1000 for timestamp, _ in batch)
                    after = batch[-1][0]
            assert len(ages) >= count
            assert camera.diagnostics()["buffer_overruns"] == 0
            return ages[:count]
        finally:
            camera.stop()


def main():
    modes = ("desktop_poll_66ms", "desktop_ready", "signin_sleep_25ms", "signin_ready")
    observations = {mode: [] for mode in modes}
    for order in (modes, modes[::-1]):
        for mode in order:
            observations[mode].extend(measure(mode, 60))
    results = {}
    for mode, ages in observations.items():
        results[mode] = {"p50_ms": round(median(ages), 3),
                         "p95_ms": round(sorted(ages)[math.ceil(.95 * len(ages)) - 1], 3),
                         "samples": len(ages)}
    print(json.dumps({"scope": __doc__, "results": results}, indent=2))


if __name__ == "__main__":
    main()
