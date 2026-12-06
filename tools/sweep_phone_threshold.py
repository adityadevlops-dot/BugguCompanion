"""Phase 5 threshold sweep for the ONNX phone detector.

phone_02.jpg is detected correctly (box lands on the phone) but only at 0.157
confidence, so it is lost to the 0.28 cut.  Rather than lower the threshold by
feel, score every labelled image at each candidate cut-off and read the
recall/precision trade-off.

    .\\venv\\Scripts\\python.exe tools\\sweep_phone_threshold.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2
import numpy as np

from buggu.study.vision_cascade import PluggableObjectDetector

BASE = Path(__file__).resolve().parent.parent
IMG_DIR = BASE / "data" / "bench_images"
MODEL = str(BASE / "data" / "models" / "yolox_nano.onnx")
THRESHOLDS = [0.10, 0.12, 0.15, 0.18, 0.20, 0.25, 0.28, 0.35, 0.45]


def phone_scores(det: PluggableObjectDetector, images: list[tuple[Path, set[str]]]) -> list[tuple[str, bool, float]]:
    """Best raw phone score per image, independent of the detector's own cut-off."""
    size = det.input_size
    in_name = det._onnx_sess.get_inputs()[0].name
    out: list[tuple[str, bool, float]] = []
    for path, truth in images:
        bgr = cv2.imread(str(path))
        if bgr is None:
            continue
        frame = cv2.resize(bgr, (480, 360))
        cvs, _ratio, _px, _py = det._letterbox(frame, size)
        inp = cvs.astype(np.float32).transpose(2, 0, 1)[None]
        raw = det._onnx_sess.run(None, {in_name: inp})[0][0]
        best = float((raw[:, 4:5] * raw[:, 5:]).max(axis=0)[67])
        out.append((path.name, "cell phone" in truth, best))
    return out


def main() -> int:
    labels = json.loads((IMG_DIR / "labels.json").read_text(encoding="utf-8"))
    images = [(IMG_DIR / n, set(t.split(","))) for n, t in labels.items() if (IMG_DIR / n).exists()]
    det = PluggableObjectDetector(backend="onnx_yolox", onnx_model_path=MODEL, score_threshold=0.0)
    if not det.available:
        print("ONNX backend unavailable")
        return 2

    rows = phone_scores(det, images)
    positives = [r for r in rows if r[1]]
    negatives = [r for r in rows if not r[1]]
    print(f"{len(positives)} phone images, {len(negatives)} non-phone images\n")
    print(f"{'image':<40} {'truth':<7} best_score")
    for name, has_phone, score in sorted(rows, key=lambda r: -r[2]):
        print(f"{name:<40} {str(has_phone):<7} {score:.3f}")

    print(f"\n{'threshold':>9} {'recall':>8} {'precision':>10} {'TP':>3} {'FP':>3} {'FN':>3}")
    print("-" * 48)
    best = None
    for th in THRESHOLDS:
        tp = sum(1 for _n, _h, s in positives if s >= th)
        fn = len(positives) - tp
        fp = sum(1 for _n, _h, s in negatives if s >= th)
        recall = tp / max(1, len(positives))
        precision = tp / max(1, tp + fp)
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        print(f"{th:>9.2f} {recall:>8.2f} {precision:>10.2f} {tp:>3} {fp:>3} {fn:>3}")
        if best is None or f1 > best[0]:
            best = (f1, th, recall, precision, tp, fp, fn)
    print(f"\nbest F1={best[0]:.3f} at threshold={best[1]:.2f} "
          f"(recall={best[2]:.2f} precision={best[3]:.2f} TP={best[4]} FP={best[5]} FN={best[6]})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
