"""A/B benchmark of the same SFace weights via OpenCV and optional ONNX Runtime CPU."""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import sys
from time import perf_counter_ns, process_time_ns

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["OPENBLAS_NUM_THREADS"] = "1"

from backend.viso.recognition import DEFAULT_THRESHOLD, FaceEngine, ProfileMatcher
import cv2
import numpy as np


class RuntimeRecognizer:
    def __init__(self, ort, alignment, model, threads):
        self.alignCrop = alignment.alignCrop
        options = ort.SessionOptions()
        options.log_severity_level = 3
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self.session = ort.InferenceSession(model, sess_options=options, providers=["CPUExecutionProvider"])
        (input_spec,) = self.session.get_inputs()
        self.input_name = input_spec.name
        assert input_spec.shape == [1, 3, 112, 112]

    def feature(self, aligned):
        blob = cv2.dnn.blobFromImage(aligned, 1.0, (112, 112), swapRB=True)
        return self.session.run(None, {self.input_name: blob})[0]


def measure(engine, recognizer, frames, count):
    engine.recognizer = recognizer
    for step in range(9):
        engine.observe(frames[step % len(frames)])
    elapsed, sface = [], []

    class TimedRecognizer:
        alignCrop = recognizer.alignCrop

        def feature(self, aligned):
            started = perf_counter_ns()
            embedding = recognizer.feature(aligned)
            sface.append((perf_counter_ns() - started) / 1e6)
            return embedding

    engine.recognizer = TimedRecognizer()
    began = process_time_ns()
    for step in range(count):
        started = perf_counter_ns()
        assert engine.observe(frames[step % len(frames)]).embedding is not None
        elapsed.append((perf_counter_ns() - started) / 1e6)
    return elapsed, sface, (process_time_ns() - began) / count / 1e6


def stats(values):
    return {"p50_ms": round(statistics.median(values), 2),
            "p95_ms": round(sorted(values)[math.ceil(.95 * len(values)) - 1], 2)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ort-dir", required=True, type=Path)
    parser.add_argument("--frames", type=int, default=60, help="Observations per block (two blocks per backend).")
    parser.add_argument("--ort-threads", type=int, default=4)
    args = parser.parse_args()
    if not 10 <= args.frames <= 500 or not 1 <= args.ort_threads <= 32:
        parser.error("Use 10–500 observations and 1–32 ORT threads.")
    sys.path.insert(0, str(args.ort_dir.resolve(strict=True)))
    import onnxruntime as ort

    model_dir = ROOT / "models"
    manifest = json.loads((model_dir / "manifest.json").read_text())
    model = next(item for item in manifest["models"] if item["file"] == "face_recognition_sface_2021dec.onnx")
    payload = (model_dir / model["file"]).read_bytes()
    assert hashlib.sha256(payload).hexdigest() == model["sha256"]

    frames = []
    for filename in ("obama.jpg", "obama2.jpg", "biden.jpg"):
        photo = cv2.imread(str(ROOT / "tests" / ".fixtures" / filename))
        if photo is None:
            raise FileNotFoundError(filename)
        height, width = photo.shape[:2]
        scale = min(1, 960 / max(height, width))
        frames.append(cv2.resize(photo, (round(width * scale), round(height * scale))) if scale < 1 else photo)

    engine = FaceEngine(model_dir)
    try:
        original = engine.recognizer
        engine.warmup()
        began = perf_counter_ns()
        runtime = RuntimeRecognizer(ort, original, payload, args.ort_threads)
        initialized_ms = (perf_counter_ns() - began) / 1e6
        previous = [engine.observe(frame) for frame in frames]
        engine.recognizer = runtime
        candidate = [engine.observe(frame) for frame in frames]
        assert all(item.embedding is not None for item in previous + candidate)
        assert [item.attention.eyes for item in previous] == [item.attention.eyes for item in candidate]
        vector_delta = max(float(np.max(np.abs(old.embedding - new.embedding))) for old, new in zip(previous, candidate))
        scores = []
        matchers = [ProfileMatcher({"embedding": item.embedding}) for item in previous]
        matchers += [ProfileMatcher({"embedding": previous[0].embedding,
                                     "templates": [previous[0].embedding, previous[1].embedding]})]
        for matcher in matchers:
            scores.extend((matcher.score(old.embedding), matcher.score(new.embedding)) for old, new in zip(previous, candidate))
        score_delta = max(abs(old - new) for old, new in scores)
        different_decisions = sum((old >= DEFAULT_THRESHOLD) != (new >= DEFAULT_THRESHOLD) for old, new in scores)

        rows = {"opencv": [], "ort_cpu": []}
        for name, recognizer in (("opencv", original), ("ort_cpu", runtime), ("ort_cpu", runtime), ("opencv", original)):
            rows[name].append(measure(engine, recognizer, frames, args.frames))

        print(json.dumps({
            "scope": "Three public test portraits; warm CPU inference only; no camera, profiles, or sign-in",
            "opencv": cv2.__version__, "opencv_threads": cv2.getNumThreads(),
            "onnxruntime": ort.__version__, "ort_threads": args.ort_threads, "sample_count_per_backend": 2 * args.frames,
            "ort_session_init_ms_after_import": round(initialized_ms, 2),
            "max_abs_normalized_embedding_delta": vector_delta, "max_abs_score_delta": score_delta,
            "threshold_decisions_changed": different_decisions, "score_comparisons": len(scores),
            "results": {name: {"full_observation": stats([sample for row in samples for sample in row[0]]),
                               "sface": stats([sample for row in samples for sample in row[1]]),
                               "process_cpu_ms_per_frame": round(statistics.mean(row[2] for row in samples), 2)}
                        for name, samples in rows.items()},
        }, indent=2))
    finally:
        engine.close()


if __name__ == "__main__":
    main()
