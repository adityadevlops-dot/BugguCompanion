"""Phase 5: measure phone-detection recall on a labelled image set, per backend.

Uses real photographs in `data/bench_images/` (labels in `labels.json`) rather
than a live camera, so the same numbers can be reproduced:

    .\\venv\\Scripts\\python.exe tools\\bench_phone_detection.py

Nothing here touches the camera, so it is safe and repeatable; the live-camera
benchmark remains `tools/phone_benchmark.py`.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2
import numpy as np

from buggu.study.vision_cascade import PluggableObjectDetector

BASE = Path(__file__).resolve().parent.parent
IMG_DIR = BASE / "data" / "bench_images"
TARGETS = {"cell phone", "book"}


def load_set() -> list[tuple[Path, str]]:
    labels = json.loads((IMG_DIR / "labels.json").read_text(encoding="utf-8"))
    return [(IMG_DIR / name, truth) for name, truth in labels.items() if (IMG_DIR / name).exists()]


def evaluate(backend: str, onnx_path: str, images: list[tuple[Path, str]], size: int) -> dict:
    det = PluggableObjectDetector(backend=backend, onnx_model_path=onnx_path)
    rows = []
    for path, truth_csv in images:
        bgr = cv2.imread(str(path))
        if bgr is None:
            continue
        rgb_full = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        # MediaPipe is fed the size production uses.  The ONNX backend
        # letterboxes internally, so it gets the same 480x360 crop the worker
        # actually produces (not the raw photo, which would flatter it).
        small = cv2.resize(rgb_full, (480, 360))
        t = time.perf_counter()
        dets = det.detect(small)
        ms = (time.perf_counter() - t) * 1000
        found = sorted({d.label for d in dets if d.label in TARGETS})
        truth = set(truth_csv.split(","))
        best = max((d.confidence for d in dets if d.label == "cell phone"), default=0.0)
        rows.append(
            {
                "image": path.name,
                "truth": truth_csv,
                "found": found,
                "has_phone": "cell phone" in truth,
                "phone_conf": round(best, 3),
                "ms": round(ms, 1),
            }
        )
    return {"backend": backend, "available": det.available, "rows": rows}


def summarise(result: dict) -> dict:
    rows = result["rows"]
    phone_cases = [r for r in rows if r["has_phone"]]
    non_phone = [r for r in rows if not r["has_phone"]]
    tp = sum(1 for r in phone_cases if "cell phone" in r["found"])
    fn = len(phone_cases) - tp
    fp = sum(1 for r in non_phone if "cell phone" in r["found"])
    tn = len(non_phone) - fp
    book_cases = [r for r in rows if "book" in r["truth"]]
    book_ok = sum(1 for r in book_cases if "book" in r["found"])
    return {
        "backend": result["backend"],
        "available": result["available"],
        "recall": tp / max(1, len(phone_cases)),
        "precision": tp / max(1, tp + fp),
        "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "book_recall": book_ok / max(1, len(book_cases)),
        "mean_ms": float(np.mean([r["ms"] for r in rows])) if rows else 0.0,
    }


def main() -> int:
    images = load_set()
    if not images:
        print("No labelled images in data/bench_images.")
        return 2
    print(f"{len(images)} labelled images\n")

    onnx_path = str(BASE / "data" / "models" / "yolox_nano.onnx")
    runs = [
        evaluate("mediapipe", "", images, 320),
        evaluate("onnx_yolox", onnx_path, images, 416),
    ]
    for run in runs:
        print(f"--- {run['backend']} (available={run['available']}) ---")
        for r in run["rows"]:
            mark = "OK " if r["has_phone"] == ("cell phone" in r["found"]) else "!! "
            print(
                f"  {mark}{r['image']:<14} truth={r['truth']:<18} "
                f"found={str(r['found']):<26} conf={r['phone_conf']:<5} {r['ms']:>5.1f}ms"
            )
        s = summarise(run)
        print(
            f"  => phone recall={s['recall']:.2f} precision={s['precision']:.2f} "
            f"(TP={s['tp']} FP={s['fp']} FN={s['fn']} TN={s['tn']}) "
            f"book_recall={s['book_recall']:.2f} mean={s['mean_ms']:.1f}ms\n"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
