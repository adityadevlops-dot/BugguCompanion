"""Phase 5: alert-level cross-trigger test on real photos.

Detection recall is not the product behaviour — a PHONE_ALERT is.  This replays
each photo through the real gate chain (pitch gate -> detector -> temporal vote
-> PHONE_ALERT) and reports whether a book/laptop/empty desk produces a false
"phone mat chalao" alert.

    .\\venv\\Scripts\\python.exe tools\\bench_phone_alerts.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2

from buggu.study.vision_cascade import LookDownEpisodeCascade, PluggableObjectDetector

BASE = Path(__file__).resolve().parent.parent
IMG_DIR = BASE / "data" / "bench_images"


def simulate(det: PluggableObjectDetector, rgb, seconds: float = 6.0) -> tuple[int, int]:
    """Feed one image repeatedly through the real pitch gate + vote window.

    6 s of continuous look-down: the cascade needs ``pitch_trigger_s`` (2 s)
    before the first sample, then 4 fps sampling fills the 4-frame vote window.
    """
    cascade = LookDownEpisodeCascade()
    small = cv2.resize(rgb, (480, 360))
    t = 100.0
    phone_alerts = 0
    samples = 0
    frames = int(seconds / 0.25)
    for _ in range(frames):
        should_sample, _ = cascade.update_pitch(t, pitch_down=True, is_typing=False)
        if should_sample:
            samples += 1
            dets = det.detect(small)
            for ev in cascade.feed_detections(t, dets, hand_in_lower=True, hand_x=0.5):
                if ev.get("event") == "PHONE_ALERT":
                    phone_alerts += 1
        t += 0.25
    return phone_alerts, samples


def main() -> int:
    labels = json.loads((IMG_DIR / "labels.json").read_text(encoding="utf-8"))
    onnx = str(BASE / "data" / "models" / "yolox_nano.onnx")
    det = PluggableObjectDetector(backend="onnx_yolox", onnx_model_path=onnx)
    if not det.available:
        print("ONNX backend unavailable")
        return 2

    print(f"{'image':<14} {'truth':<12} {'alert?':<8} {'expected':<9} verdict")
    print("-" * 68)
    wrong = 0
    for name, truth in labels.items():
        bgr = cv2.imread(str(IMG_DIR / name))
        if bgr is None:
            continue
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        alerts, _ = simulate(det, rgb)
        expected_alert = "cell phone" in {t.strip() for t in truth.split(",")}
        actual = alerts > 0
        ok = actual == expected_alert
        wrong += 0 if ok else 1
        print(f"{name:<14} {truth:<12} {str(actual):<8} {str(expected_alert):<9} {'OK' if ok else 'WRONG'}")

    # Covered-lens safety: an all-black frame must never alert.
    black_alerts, _ = simulate(det, __import__("numpy").zeros((480, 640, 3), dtype="uint8"))
    print(f"\ncovered-lens (all black): alerts={black_alerts} "
          f"{'OK (suppressed)' if black_alerts == 0 else 'WRONG'}")
    wrong += 0 if black_alerts == 0 else 1

    print(f"\nalert-level errors: {wrong}/{len(labels) + 1}")
    return 0 if wrong == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
