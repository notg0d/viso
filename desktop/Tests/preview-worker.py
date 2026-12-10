"""Synthetic producer for the desktop client's preview test. No camera or models."""

import json
import sys


def emit(message):
    print(json.dumps(message), flush=True)


for line in sys.stdin:
    request = json.loads(line)
    command = request["command"]
    if command == "shutdown":
        break
    frames = range(1, 2) if command == "first" else range(2, 101)
    for frame in frames:
        emit({"event": "preview", "frame": frame})
    emit({"id": request["id"], "result": {"complete": True}})
