"""Interactive phone-detection benchmark for Buggu Study Mode.

Run this yourself in an interactive PowerShell session:
    .\\venv\\Scripts\\python.exe tools\\phone_benchmark.py

Records frames ONLY in memory (never saved or uploaded) and writes numeric metrics
to docs/PHONE_BENCHMARK.md.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import time

import cv2
import mediapipe as mp
from mediapipe.tasks import python as mp_python
from mediapipe.tasks.python import vision as mp_vision
import numpy as np
import psutil

from buggu.config import BASE_DIR, FACE_LANDMARKER_PATH
from buggu.study.vision_cascade import (
    HandPresenceDetector,
    LookDownEpisodeCascade,
    PluggableObjectDetector,
)
from buggu.vision_worker import DrowsinessAnalyzer, _pitch_from_matrix

SCENES: list[tuple[str, str, bool]] = [
    ("reading_book", "Hold/read a physical book or notebook on your desk.", False),
    ("writing_notes", "Write notes on paper with a pen.", False),
    ("typing", "Type normally on your laptop keyboard.", False),
    ("phone_lap_height", "Hold and use your phone at lap height (below desk).", True),
    ("phone_held_up", "Hold your phone up at chest/face height.", True),
    ("phone_on_desk", "Use your phone resting flat on the desk.", True),
    ("no_phone_looking_down", "Look down at empty desk/hands with NO phone.", False),
]


def run_benchmark(scene_sec: float = 120.0) -> int:
    opts = mp_vision.FaceLandmarkerOptions(
        base_options=mp_python.BaseOptions(model_asset_path=str(FACE_LANDMARKER_PATH)),
        output_face_blendshapes=True,
        output_facial_transformation_matrixes=True,
        num_faces=1,
    )
    landmarker = mp_vision.FaceLandmarker.create_from_options(opts)
    obj_det = PluggableObjectDetector()
    hand_det = HandPresenceDetector()

    print(f"Object detector backend={obj_det.backend} available={obj_det.available}")
    print(f"Hand detector available={hand_det.available}")
    if not obj_det.available:
        print("WARNING: No object detector model found (e.g. data/models/efficientdet_lite0.tflite). Phone recall will be 0.")

    cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
    if not cap.isOpened():
        print("ERROR: Could not open webcam.")
        return 1

    proc = psutil.Process()
    results: list[dict] = []
    tp = fp = fn = tn = 0

    try:
        for scene_id, instr, expected_phone in SCENES:
            input(f"\n[SCENE: {scene_id}] {instr}\nPress Enter to record ({int(scene_sec)}s in-memory)...")
            analyzer = DrowsinessAnalyzer()
            cascade = LookDownEpisodeCascade()
            frames: list[np.ndarray] = []

            t0 = time.monotonic()
            while (time.monotonic() - t0) < scene_sec:
                ok, frame = cap.read()
                if ok and frame is not None:
                    frames.append(frame)
                time.sleep(0.14)  # ~7 fps capture

            latencies_ms: list[float] = []
            phone_det_frames = 0
            book_det_frames = 0
            phone_alerts = 0
            proc.cpu_percent(interval=None)
            t_sim = 1000.0

            for frame in frames:
                t_f0 = time.perf_counter()
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
                res = landmarker.detect(mp_img)
                pitch = 0.0
                if res.face_blendshapes:
                    if res.facial_transformation_matrixes:
                        pitch = _pitch_from_matrix(np.array(res.facial_transformation_matrixes[0]))
                    analyzer.update(t_sim, True, pitch_deg=pitch)
                    pitch_down = (pitch - analyzer.base_pitch) > 15.0
                    should_sample, _ = cascade.update_pitch(t_sim, pitch_down=pitch_down)
                    if should_sample and obj_det.available:
                        small = cv2.resize(rgb, (320, 240))
                        dets = obj_det.detect(small)
                        if any(d.label == "cell phone" for d in dets):
                            phone_det_frames += 1
                        if any(d.label == "book" for d in dets):
                            book_det_frames += 1
                        hand_low, hand_x = hand_det.analyze(small) if hand_det.available else (False, 0.0)
                        evs = cascade.feed_detections(t_sim, dets, hand_in_lower=hand_low, hand_x=hand_x)
                        phone_alerts += sum(1 for e in evs if e.get("event") == "PHONE_ALERT")
                latencies_ms.append((time.perf_counter() - t_f0) * 1000.0)
                t_sim += 0.14

            cpu_pct = proc.cpu_percent(interval=None)
            frames.clear()  # drop in-memory frames immediately

            predicted_phone = phone_alerts > 0
            if expected_phone and predicted_phone:
                tp += 1
            elif not expected_phone and predicted_phone:
                fp += 1
            elif expected_phone and not predicted_phone:
                fn += 1
            else:
                tn += 1

            mean_lat = float(np.mean(latencies_ms)) if latencies_ms else 0.0
            row = {
                "scene": scene_id,
                "expected_phone": expected_phone,
                "frames": len(latencies_ms),
                "phone_det_frames": phone_det_frames,
                "book_det_frames": book_det_frames,
                "phone_alerts": phone_alerts,
                "mean_latency_ms": round(mean_lat, 2),
                "cpu_pct": round(cpu_pct, 1),
            }
            results.append(row)
            print("  Result:", row)
    finally:
        cap.release()
        landmarker.close()

    precision = round(tp / max(1, tp + fp), 3)
    recall = round(tp / max(1, tp + fn), 3)
    lap_row = next((r for r in results if r["scene"] == "phone_lap_height"), None)
    lap_visible = bool(lap_row and (lap_row["phone_det_frames"] > 0 or lap_row["phone_alerts"] > 0))

    print(f"\n=== SUMMARY ===\nPrecision={precision} | Recall={recall} | Lap-height visible={lap_visible}")

    out_path = Path(BASE_DIR) / "docs" / "PHONE_BENCHMARK.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Phone Detection Benchmark Results",
        "",
        f"- Backend: `{obj_det.backend}` (available={obj_det.available})",
        f"- Precision: `{precision}` (TP={tp}, FP={fp})",
        f"- Recall: `{recall}` (TP={tp}, FN={fn})",
        f"- Lap-height phone visible to camera: `{lap_visible}`",
        "",
        "| Scene | Expected Phone | Frames | Phone Det Frames | Book Det Frames | Phone Alerts | Mean Latency (ms) | CPU % |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for r in results:
        lines.append(
            f"| {r['scene']} | {r['expected_phone']} | {r['frames']} | {r['phone_det_frames']} | "
            f"{r['book_det_frames']} | {r['phone_alerts']} | {r['mean_latency_ms']} | {r['cpu_pct']} |"
        )
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Saved numeric results to {out_path}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--scene-sec", type=float, default=120.0, help="Seconds per scene (default 120s)")
    args = ap.parse_args()
    raise SystemExit(run_benchmark(args.scene_sec))
