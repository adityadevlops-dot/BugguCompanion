"""Separate-process MediaPipe vision worker (FaceLandmarker + pitch-gated ObjectDetector cascade)."""

import argparse
import collections
import json
import math
import os
import socket
import threading
import time
from typing import Optional

import cv2
import mediapipe as mp
from mediapipe.tasks import python as mp_python
from mediapipe.tasks.python import vision as mp_vision
import numpy as np

from .config import FACE_LANDMARKER_PATH
from .study.vision_cascade import (
    HandPresenceDetector,
    LookDownEpisodeCascade,
    PluggableObjectDetector,
)
from .study.win_events import get_input_idle_seconds


class DrowsinessAnalyzer:
    """Computes pitch-compensated PERCLOS, blink duration, head pitch, yawn, and lighting-aware calibration."""

    def __init__(self) -> None:
        self.state = "ALERT"  # ALERT -> SUSPECT -> DROWSY
        self.presence = "AWAY"
        self._calib_samples: list[tuple[float, float, float]] = []
        self.calib_done = False
        self.base_blink = 0.12
        self.base_pitch = 0.0
        self.base_luma = 128.0
        self._luma_shift_frames = 0

        self._window_60s: collections.deque[tuple[float, bool]] = collections.deque()
        self._eyes_closed_since: float | None = None
        self._yawn_since: float | None = None
        self._last_drowsy_emit = -100.0
        self._last_yawn_emit = -100.0
        self._last_seen = 0.0
        self._was_away = False

    def reset_calibration(self) -> None:
        self.calib_done = False
        self._calib_samples.clear()
        self._luma_shift_frames = 0

    def update(
        self,
        now: float,
        face_detected: bool,
        blink_score: float = 0.0,
        jaw_open: float = 0.0,
        pitch_deg: float = 0.0,
        eye_look_down: float = 0.0,
        mean_luma: Optional[float] = None,
    ) -> list[dict]:
        events: list[dict] = []
        if not face_detected:
            self._eyes_closed_since = None
            self._yawn_since = None
            if self._last_seen and (now - self._last_seen) > 8.0 and self.presence != "AWAY":
                self.presence = "AWAY"
                self._was_away = True
                events.append({"event": "PRESENCE", "presence": "AWAY"})
            return events

        if self._was_away and (now - self._last_seen) > 120.0:
            events.append({"event": "WELCOME_BACK"})
        self._was_away = False
        self._last_seen = now
        if self.presence != "PRESENT":
            self.presence = "PRESENT"
            events.append({"event": "PRESENCE", "presence": "PRESENT"})

        luma_val = float(mean_luma) if mean_luma is not None else self.base_luma

        # Recalibrate if ambient lighting changes significantly
        if self.calib_done and mean_luma is not None:
            if abs(luma_val - self.base_luma) > 35.0:
                self._luma_shift_frames += 1
                if self._luma_shift_frames >= 15:
                    self.reset_calibration()
            else:
                self._luma_shift_frames = 0

        # Personal baseline calibration (~35 alert samples ≈ 5s)
        if not self.calib_done:
            if blink_score < 0.45:
                self._calib_samples.append((blink_score, pitch_deg, luma_val))
            if len(self._calib_samples) >= 35:
                self.base_blink = float(np.median([s[0] for s in self._calib_samples]))
                self.base_pitch = float(np.median([s[1] for s in self._calib_samples]))
                self.base_luma = float(np.median([s[2] for s in self._calib_samples]))
                self.calib_done = True

        # Compensate eyelid closure for head pitch & downward gaze so looking down does not false-trigger
        pitch_delta = max(0.0, pitch_deg - self.base_pitch)
        comp_blink = max(0.0, blink_score - (0.22 * eye_look_down) - (0.006 * pitch_delta))

        eye_thresh = min(0.75, self.base_blink + 0.38)
        eyes_closed = comp_blink >= eye_thresh

        # 60s PERCLOS window
        self._window_60s.append((now, eyes_closed))
        while self._window_60s and (now - self._window_60s[0][0]) > 60.0:
            self._window_60s.popleft()
        perclos = sum(1 for _, c in self._window_60s if c) / max(1, len(self._window_60s))

        # Blink duration (>400ms = microsleep)
        if eyes_closed:
            if self._eyes_closed_since is None:
                self._eyes_closed_since = now
            closed_dur = now - self._eyes_closed_since
        else:
            self._eyes_closed_since = None
            closed_dur = 0.0

        # Yawn detection
        if jaw_open >= 0.55:
            if self._yawn_since is None:
                self._yawn_since = now
            yawn_dur = now - self._yawn_since
        else:
            self._yawn_since = None
            yawn_dur = 0.0

        if yawn_dur >= 1.2 and (now - self._last_yawn_emit) > 25.0:
            self._last_yawn_emit = now
            events.append({"event": "YAWN_ALERT"})

        pitch_nod = pitch_delta > 16.0

        # Hysteresis: ALERT -> SUSPECT -> DROWSY (never trigger drowsy on look-down unless eyes truly closed)
        new_state = self.state
        reason = ""
        truly_closed = blink_score >= 0.65 and eyes_closed
        if (closed_dur >= 0.85 and pitch_nod and truly_closed) or (not pitch_nod and (closed_dur >= 1.2 or perclos >= 0.40)) or (closed_dur >= 1.5 and perclos >= 0.40):
            new_state = "DROWSY"
            reason = "head_nod" if pitch_nod else ("microsleep" if closed_dur >= 1.2 else "perclos")
        elif closed_dur >= 0.40 or perclos >= 0.22:
            if self.state == "ALERT":
                new_state = "SUSPECT"
                reason = "blink"
        else:
            if self.state != "ALERT" and perclos < 0.15:
                new_state = "ALERT"

        if new_state != self.state:
            self.state = new_state
            events.append({"event": "VISION_STATE", "state": new_state, "perclos": round(perclos, 2), "reason": reason})

        if new_state == "DROWSY" and (now - self._last_drowsy_emit) > 25.0:
            self._last_drowsy_emit = now
            events.append({"event": "DROWSY_ALERT", "perclos": round(perclos, 2), "reason": reason})

        return events


def _pitch_from_matrix(mat: np.ndarray) -> float:
    sy = math.sqrt(mat[0, 0] ** 2 + mat[1, 0] ** 2)
    if sy > 1e-6:
        return math.degrees(math.atan2(-mat[2, 0], sy))
    return 0.0


def run_worker(port: int) -> None:
    opts = mp_vision.FaceLandmarkerOptions(
        base_options=mp_python.BaseOptions(model_asset_path=str(FACE_LANDMARKER_PATH)),
        output_face_blendshapes=True,
        output_facial_transformation_matrixes=True,
        num_faces=1,
    )
    landmarker = mp_vision.FaceLandmarker.create_from_options(opts)
    obj_detector = PluggableObjectDetector()
    hand_detector = HandPresenceDetector()
    analyzer = DrowsinessAnalyzer()
    cascade = LookDownEpisodeCascade()

    sock = socket.create_connection(("127.0.0.1", port), timeout=5.0)
    ctrl_state = {"paper_study": False, "meeting_active": False}
    running = True

    def _ctrl_reader() -> None:
        buf = ""
        while running:
            try:
                chunk = sock.recv(1024)
                if not chunk:
                    break
                buf += chunk.decode("utf-8", errors="ignore")
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    if line.strip():
                        msg = json.loads(line)
                        if msg.get("cmd") == "set_context":
                            ctrl_state["paper_study"] = bool(msg.get("paper_study", False))
                            ctrl_state["meeting_active"] = bool(msg.get("meeting_active", False))
            except Exception:
                break

    threading.Thread(target=_ctrl_reader, daemon=True).start()

    cap: Optional[cv2.VideoCapture] = None
    backoff_s = 2.0
    unavailable_emitted = False
    fail_streak = 0
    show_preview = os.getenv("BUGGU_VISION_PREVIEW", "true").strip().lower() in ("1", "true", "yes")
    last_dets: list = []
    last_upright_obj_check = 0.0

    def _emit_ev(ev: dict) -> None:
        sock.sendall((json.dumps(ev) + "\n").encode("utf-8"))

    def _release_cap(reason: str) -> None:
        nonlocal cap, unavailable_emitted
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass
            cap = None
        cascade.reset_episode()
        if not unavailable_emitted:
            unavailable_emitted = True
            _emit_ev({"event": "VISION_UNAVAILABLE", "reason": reason})

    try:
        while running:
            if ctrl_state["meeting_active"]:
                _release_cap("meeting_active")
                time.sleep(2.0)
                continue

            if cap is None or not cap.isOpened():
                cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
                if not cap.isOpened():
                    _release_cap("camera_open_failed")
                    time.sleep(backoff_s)
                    backoff_s = min(15.0, backoff_s * 2.0)
                    continue
                backoff_s = 2.0
                if unavailable_emitted:
                    unavailable_emitted = False
                    _emit_ev({"event": "VISION_AVAILABLE"})

            ok, frame = cap.read()
            if not ok or frame is None:
                fail_streak += 1
                if fail_streak >= 10:
                    _release_cap("camera_frames_stopped")
                    fail_streak = 0
                    time.sleep(backoff_s)
                    backoff_s = min(15.0, backoff_s * 2.0)
                else:
                    time.sleep(0.15)
                continue

            fail_streak = 0
            mean_luma = float(np.mean(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)))
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            res = landmarker.detect(mp_img)

            now = time.monotonic()
            idle_s = get_input_idle_seconds()
            is_typing = idle_s < 3.0
            paper_study = ctrl_state["paper_study"]
            blink = jaw = pitch = 0.0
            face_ok = bool(res.face_blendshapes)

            if face_ok:
                bs = {b.category_name: b.score for b in res.face_blendshapes[0]}
                blink = max(bs.get("eyeBlinkLeft", 0.0), bs.get("eyeBlinkRight", 0.0))
                eye_look_down = max(bs.get("eyeLookDownLeft", 0.0), bs.get("eyeLookDownRight", 0.0))
                jaw = bs.get("jawOpen", 0.0)
                if res.facial_transformation_matrixes:
                    pitch = _pitch_from_matrix(np.array(res.facial_transformation_matrixes[0]))

                events = analyzer.update(
                    now,
                    True,
                    blink_score=blink,
                    jaw_open=jaw,
                    pitch_deg=pitch,
                    eye_look_down=eye_look_down,
                    mean_luma=mean_luma,
                )

                pitch_down = analyzer.calib_done and (pitch - analyzer.base_pitch) > 15.0
                should_sample, cascade_evs = cascade.update_pitch(
                    now,
                    pitch_down=pitch_down,
                    is_typing=is_typing,
                    paper_study=paper_study,
                    idle_s=idle_s,
                )
                events.extend(cascade_evs)

                # Run object detector on 480x360 during look-down episode (4 fps) OR upright (~2 fps) so phone in hand is always caught
                upright_sample = (now - last_upright_obj_check) >= 0.5
                if (should_sample or upright_sample) and (obj_detector.available or hand_detector.available):
                    if upright_sample:
                        last_upright_obj_check = now
                    det_rgb = cv2.resize(rgb, (480, 360))
                    dets = obj_detector.detect(det_rgb) if obj_detector.available else []
                    last_dets = dets
                    hand_lower, hand_x = hand_detector.analyze(det_rgb) if hand_detector.available else (False, 0.0)
                    events.extend(cascade.feed_detections(now, dets, hand_in_lower=hand_lower, hand_x=hand_x))
            else:
                cascade.reset_episode()
                last_dets = []
                events = analyzer.update(now, False)

            if show_preview:
                vis = cv2.resize(frame, (480, 360))
                fh, fw = vis.shape[:2]
                sx, sy = fw / 480.0, fh / 360.0
                for d in last_dets:
                    x, y, bw, bh = d.bbox
                    x1, y1, x2, y2 = int(x * sx), int(y * sy), int((x + bw) * sx), int((y + bh) * sy)
                    col = (0, 0, 255) if d.label == "cell phone" else (0, 220, 0)
                    cv2.rectangle(vis, (x1, y1), (x2, y2), col, 2)
                    cv2.putText(vis, f"{d.label} {d.confidence:.2f}", (x1, max(16, y1 - 6)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, col, 2)
                cal_txt = "DONE" if analyzer.calib_done else f"{len(analyzer._calib_samples)}/35"
                cv2.putText(vis, f"Face:{'YES' if face_ok else 'NO'} | Calib:{cal_txt} | State:{analyzer.state}", (10, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (0, 255, 180), 2)
                cv2.putText(vis, f"Blink:{blink:.2f} Jaw:{jaw:.2f} Pitch:{pitch:+.1f} | Obj:{'ON' if obj_detector.available else 'OFF'}", (10, 44), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (255, 220, 80), 1)
                cv2.imshow("Buggu Vision (Study Mode)", vis)
                cv2.waitKey(1)

            for ev in events:
                _emit_ev(ev)

            time.sleep(0.14)  # ~7 fps CPU-friendly FaceLandmarker
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass
    finally:
        running = False
        if cap is not None:
            cap.release()
        if show_preview:
            cv2.destroyAllWindows()
        landmarker.close()
        sock.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    run_worker(args.port)
