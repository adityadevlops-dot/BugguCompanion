"""Study Mode vision cascade: pitch-gated object detection, hand boost, and temporal phone fusion.

Pluggable object detector backends (configured via buggu.config):
- "mediapipe": EfficientDet-Lite0 (.tflite) — Apache-2.0 license
- "onnx_yolox": YOLOX-nano (.onnx via onnxruntime) — Apache-2.0 license
- "onnx_yolov8": YOLOv8n (.onnx via onnxruntime) — AGPL-3.0 license
"""

from __future__ import annotations

import collections
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import cv2
import numpy as np

from ..config import (
    EFFICIENTDET_LITE0_PATH,
    HAND_LANDMARKER_PATH,
    VISION_OBJECT_BACKEND,
    VISION_ONNX_MODEL_PATH,
)
from ..events import LOG


@dataclass(frozen=True)
class Detection:
    label: str  # "cell phone" | "book" | ...
    confidence: float
    bbox: tuple[int, int, int, int] = (0, 0, 0, 0)


class PluggableObjectDetector:
    """Swappable object detector: MediaPipe EfficientDet-Lite0 or ONNX YOLOX.

    Phase 5: the ONNX branch used to assume a 640x640 input and pre-decoded
    `(batch, boxes, 85)` tensors.  The shipped YOLOX-nano export is different in
    **four** ways, all found by probing the real model:

    * input is 416x416 (640 raised `InvalidArgument: Got 640 Expected: 416`);
    * it expects **BGR**, not RGB (RGB collapsed objectness from 0.84 to 0.0004
      on a clean phone photo);
    * it expects 0-255 values with **no** normalisation (dividing by 255 did the
      same);
    * rows are **raw grid regressions** in the standard YOLOX ann grid
      (52/26/13 for strides 8/16/32), not finished boxes, and class ids are
      zero-indexed COCO-80 (phone = 67), verified by checking that only the
      `book` score column fires on book photos.

    Everything below is driven by the session's declared shape, and the decoder
    is validated by a test that the decoded centre falls inside its own grid cell.
    """

    # Zero-indexed COCO-80 names (torchvision order) — the export adds 1.
    _COCO80 = (
        "person bicycle car motorcycle airplane bus train truck boat traffic-light fire-hydrant "
        "stop-sign parking-meter bench bird cat dog horse sheep cow elephant bear zebra giraffe "
        "backpack umbrella handbag tie suitcase frisbee skis snowboard sports-ball kite baseball-bat "
        "baseball-glove skateboard surfboard tennis-racket bottle wine-glass cup fork knife spoon bowl "
        "banana apple sandwich orange broccoli carrot hot-dog pizza donut cake chair couch potted-plant "
        "bed dining-table toilet tv laptop mouse remote keyboard cell-phone microwave oven toaster sink "
        "refrigerator book clock vase scissors teddy-bear hair-drier toothbrush"
    ).split()
    _WANTED = {"cell phone": (67, "cell-phone"), "book": (73, "book")}

    def __init__(
        self,
        backend: str = VISION_OBJECT_BACKEND,
        onnx_model_path: str = VISION_ONNX_MODEL_PATH,
        score_threshold: float = 0.12,
    ) -> None:
        self.backend = (backend or "mediapipe").lower()
        self.onnx_model_path = onnx_model_path
        self.score_threshold = float(score_threshold)
        self._mp_detector: Any = None
        self._onnx_sess: Any = None
        self._onnx_size: int = 640
        self._grid: list[tuple[int, int, int]] = []
        self._ready = False
        self._init_backend()

    @property
    def available(self) -> bool:
        return self._ready

    @property
    def input_size(self) -> int:
        """Square input edge the ONNX graph expects (0 for MediaPipe)."""
        return self._onnx_size if self._onnx_sess is not None else 0

    def _init_backend(self) -> None:
        if self.backend == "mediapipe":
            if not Path(EFFICIENTDET_LITE0_PATH).exists():
                return
            try:
                from mediapipe.tasks import python as mp_python
                from mediapipe.tasks.python import vision as mp_vision

                opts = mp_vision.ObjectDetectorOptions(
                    base_options=mp_python.BaseOptions(model_asset_path=str(EFFICIENTDET_LITE0_PATH)),
                    score_threshold=self.score_threshold,
                    category_allowlist=["cell phone", "book"],
                    max_results=5,
                )
                self._mp_detector = mp_vision.ObjectDetector.create_from_options(opts)
                self._ready = True
            except Exception:
                self._ready = False
        elif self.backend in ("onnx_yolox", "onnx_yolov8"):
            if not self.onnx_model_path or not Path(self.onnx_model_path).exists():
                # Phase 5: a fresh checkout without the 3.6 MB model must still
                # detect phones.  Fall back to the bundled TFLite detector rather
                # than silently reporting "unavailable" (which disables Study
                # Mode phone alerts with no visible reason).
                if Path(EFFICIENTDET_LITE0_PATH).exists():
                    LOG.warning(
                        f"VISION backend '{self.backend}' requested but ONNX model "
                        f"missing ('{self.onnx_model_path}'); falling back to mediapipe."
                    )
                    self.backend = "mediapipe"
                    self._init_backend()
                return
            try:
                import onnxruntime as ort

                self._onnx_sess = ort.InferenceSession(
                    self.onnx_model_path, providers=["CPUExecutionProvider"]
                )
                shape = self._onnx_sess.get_inputs()[0].shape
                h = shape[2] if len(shape) >= 4 and isinstance(shape[2], int) else 640
                self._onnx_size = int(h)
                self._grid = self._build_grid(self._onnx_size)
                out_shape = self._onnx_sess.get_outputs()[0].shape
                n_rows = out_shape[1] if len(out_shape) >= 2 and isinstance(out_shape[1], int) else 0
                if n_rows and n_rows != len(self._grid):
                    # A different export (e.g. decoded YOLOv8); fall back to flat parsing.
                    self._grid = []
                self._ready = True
            except Exception:
                self._ready = False

    @staticmethod
    def _build_grid(size: int) -> list[tuple[int, int, int]]:
        """YOLOX ann grid: one (stride, gx, gy) per output row, strides 8/16/32."""
        cells: list[tuple[int, int, int]] = []
        for stride in (8, 16, 32):
            g = size // stride
            for gy in range(g):
                for gx in range(g):
                    cells.append((stride, gx, gy))
        return cells

    @staticmethod
    def _letterbox(bgr: np.ndarray, size: int) -> tuple[np.ndarray, float, int, int]:
        """Resize keeping aspect ratio, pad to ``size`` square. Returns (img, ratio, pad_x, pad_y)."""
        h, w = bgr.shape[:2]
        ratio = min(size / w, size / h)
        nw, nh = int(round(w * ratio)), int(round(h * ratio))
        resized = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
        canvas = np.zeros((size, size, 3), dtype=np.uint8)
        pad_x = (size - nw) // 2
        pad_y = (size - nh) // 2
        canvas[pad_y : pad_y + nh, pad_x : pad_x + nw] = resized
        return canvas, ratio, pad_x, pad_y

    def detect(self, rgb_frame: np.ndarray) -> list[Detection]:
        """Run object detection on an RGB frame (returns [] if model unavailable).

        The frame is converted back to BGR for the ONNX path because the export
        was trained on BGR; feeding RGB silently degrades it.
        """
        if not self._ready or rgb_frame is None:
            return []
        # Phase 5 safety: a dead/covered camera yields a near-uniform frame, and
        # the ONNX decoder (trained on natural images) still puts ~0.6 confidence
        # on *something*.  An all-black frame can never contain a phone, so skip
        # it instead of raising a false PHONE_ALERT from sensor failure.
        if float(np.mean(rgb_frame)) < 5.0:
            return []
        if self._mp_detector is not None:
            import mediapipe as mp

            mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb_frame)
            res = self._mp_detector.detect(mp_img)
            out: list[Detection] = []
            for det in res.detections or []:
                if not det.categories:
                    continue
                cat = det.categories[0]
                name = (cat.category_name or "").lower()
                if name in self._WANTED:
                    bb = det.bounding_box
                    out.append(
                        Detection(
                            label=name,
                            confidence=float(cat.score),
                            bbox=(bb.origin_x, bb.origin_y, bb.width, bb.height),
                        )
                    )
            return out
        if self._onnx_sess is not None:
            size = self._onnx_size
            bgr = cv2.cvtColor(rgb_frame, cv2.COLOR_RGB2BGR)
            canvas, ratio, pad_x, pad_y = self._letterbox(bgr, size)
            # 0-255, no normalisation: measured against this export.
            inp = canvas.astype(np.float32).transpose(2, 0, 1)[None, ...]
            inp_name = self._onnx_sess.get_inputs()[0].name
            outputs = self._onnx_sess.run(None, {inp_name: inp})
            return self._decode(outputs, ratio, pad_x, pad_y)
        return []

    def _decode(self, outputs: list[np.ndarray], ratio: float, pad_x: int, pad_y: int) -> list[Detection]:
        """Decode raw YOLOX rows into Detection list (pixel boxes in the input frame)."""
        if not outputs:
            return []
        arr = np.asarray(outputs[0], dtype=np.float32)
        if arr.ndim == 3:
            arr = arr[0]
        if arr.ndim != 2 or not self._grid or arr.shape[0] != len(self._grid):
            return self._decode_flat(arr)

        score = arr[:, 4:5] * arr[:, 5:]
        candidates: list[tuple[float, int, tuple[int, int, int, int]]] = []
        stride_arr = np.array([c[0] for c in self._grid], dtype=np.float32)[:, None]
        gx_arr = np.array([c[1] for c in self._grid], dtype=np.float32)[:, None]
        gy_arr = np.array([c[2] for c in self._grid], dtype=np.float32)[:, None]

        for label, (class_id, _name) in self._WANTED.items():
            col = class_id  # export uses zero-indexed COCO-80 (verified against book=73)
            if col >= score.shape[1]:
                continue
            best = score[:, col]
            keep = np.where(best >= self.score_threshold)[0]
            for idx in keep:
                tx, ty, tw, th = (float(v) for v in arr[idx, :4])
                cx = (tx + gx_arr[idx, 0]) * stride_arr[idx, 0]
                cy = (ty + gy_arr[idx, 0]) * stride_arr[idx, 0]
                bw = float(np.exp(tw) * stride_arr[idx, 0])
                bh = float(np.exp(th) * stride_arr[idx, 0])
                candidates.append(
                    (float(best[idx]), 0 if label == "cell phone" else 1,
                     self._to_xyxy(cx, cy, bw, bh, ratio, pad_x, pad_y))
                )
        return [Detection("cell phone" if cid == 0 else "book", conf, box)
                for conf, cid, box in self._nms(candidates)[:5]]

    def _decode_flat(self, arr: np.ndarray) -> list[Detection]:
        """Fallback for pre-decoded exports: boxes already absolute, class ids 0-based."""
        if arr.ndim != 2:
            return []
        out: list[Detection] = []
        if arr.shape[1] == 84 and arr.shape[0] > 84:
            arr = arr.T
        for row in arr:
            if len(row) == 84:
                scores, bbox = row[4:], row[:4]
            elif len(row) == 85:
                scores, bbox = row[5:] * row[4], row[:4]
            else:
                continue
            cid = int(np.argmax(scores))
            conf = float(scores[cid])
            label = "cell phone" if cid == 0 else ("book" if cid == 1 else None)
            if label and conf >= self.score_threshold:
                cx, cy, w, h = (float(v) for v in bbox)
                out.append(Detection(label, conf, (int(cx - w / 2), int(cy - h / 2), int(w), int(h))))
        return out[:5]

    @staticmethod
    def _to_xyxy(cx: float, cy: float, w: float, h: float, ratio: float, pad_x: int, pad_y: int) -> tuple[int, int, int, int]:
        """Map a letterboxed centre-size box back to the original frame as (x, y, w, h)."""
        x1 = (cx - w / 2.0 - pad_x) / ratio
        y1 = (cy - h / 2.0 - pad_y) / ratio
        x2 = (cx + w / 2.0 - pad_x) / ratio
        y2 = (cy + h / 2.0 - pad_y) / ratio
        return (int(x1), int(y1), int(max(0, x2 - x1)), int(max(0, y2 - y1)))

    @staticmethod
    def _nms(
        boxes: list[tuple[float, int, tuple[int, int, int, int]]], iou_thresh: float = 0.45
    ) -> list[tuple[float, int, tuple[int, int, int, int]]]:
        """Greedy non-max suppression per class (only 2 classes exist here)."""
        kept: list[tuple[float, int, tuple[int, int, int, int]]] = []
        for cls in {b[1] for b in boxes}:
            cls_boxes = sorted((b for b in boxes if b[1] == cls), key=lambda b: -b[0])
            chosen: list[tuple[float, int, tuple[int, int, int, int]]] = []
            for cand in cls_boxes:
                if all(PluggableObjectDetector._iou(cand[2], k[2]) <= iou_thresh for k in chosen):
                    chosen.append(cand)
            kept.extend(chosen)
        return sorted(kept, key=lambda b: -b[0])

    @staticmethod
    def _iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
        ax1, ay1, aw, ah = a
        bx1, by1, bw, bh = b
        ax2, ay2, bx2, by2 = ax1 + aw, ay1 + ah, bx1 + bw, by1 + bh
        ix = max(0, min(ax2, bx2) - max(ax1, bx1))
        iy = max(0, min(ay2, by2) - max(ay1, by1))
        inter = ix * iy
        union = aw * ah + bw * bh - inter
        return inter / union if union > 0 else 0.0


class HandPresenceDetector:
    """Optional MediaPipe HandLandmarker helper to boost phone confidence & detect writing."""

    def __init__(self) -> None:
        self._landmarker: Any = None
        if Path(HAND_LANDMARKER_PATH).exists():
            try:
                from mediapipe.tasks import python as mp_python
                from mediapipe.tasks.python import vision as mp_vision

                opts = mp_vision.HandLandmarkerOptions(
                    base_options=mp_python.BaseOptions(model_asset_path=str(HAND_LANDMARKER_PATH)),
                    num_hands=2,
                )
                self._landmarker = mp_vision.HandLandmarker.create_from_options(opts)
            except Exception:
                self._landmarker = None

    @property
    def available(self) -> bool:
        return self._landmarker is not None

    def analyze(self, rgb_frame: np.ndarray) -> tuple[bool, float]:
        """Return (hand_in_lower_frame, wrist_x_y_motion_proxy)."""
        if self._landmarker is None or rgb_frame is None:
            return False, 0.0
        try:
            import mediapipe as mp

            mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb_frame)
            res = self._landmarker.detect(mp_img)
            if not res.hand_landmarks:
                return False, 0.0
            in_lower = any(lm.y >= 0.55 for hand in res.hand_landmarks for lm in hand)
            mean_x = float(np.mean([hand[0].x for hand in res.hand_landmarks]))
            return in_lower, mean_x
        except Exception:
            return False, 0.0


class LookDownEpisodeCascade:
    """Manages pitch-gated 3-5 fps object detection episodes and temporal voting fusion."""

    def __init__(
        self,
        pitch_trigger_s: float = 2.0,
        episode_fps: float = 4.0,
        window_n: int = 4,
        phone_k: int = 2,
        phone_conf_thresh: float = 0.0,
        soft_check_s: float = 180.0,
    ) -> None:
        self.pitch_trigger_s = float(pitch_trigger_s)
        self.episode_interval_s = 1.0 / max(1.0, float(episode_fps))
        self.window_n = int(window_n)
        self.phone_k = int(phone_k)
        # Phase 5: the detector has already applied its own cut-off
        # (PluggableObjectDetector.score_threshold, tuned to 0.12 by
        # tools/sweep_phone_threshold.py).  Re-filtering here at a second, higher
        # value (previously 0.28) silently dropped real detections — a clear
        # phone scored 0.157 was accepted by the detector and then thrown away,
        # so no alert could ever fire for it.  0.0 means "trust the detector";
        # the temporal vote below is the safety net against one-frame noise.
        self.phone_conf_thresh = float(phone_conf_thresh)
        self.soft_check_s = float(soft_check_s)

        self.pitch_down_since: Optional[float] = None
        self.episode_active: bool = False
        self.last_episode_sample: float = 0.0
        self.phone_votes: collections.deque[bool] = collections.deque(maxlen=self.window_n)
        self.book_seen_in_episode: bool = False
        self.writing_motion_seen: bool = False
        self._last_hand_x: Optional[float] = None
        self._last_phone_emit: float = -100.0
        self._last_looking_down_emit: float = -100.0
        self._last_soft_check_emit: float = -100.0

    def reset_episode(self) -> None:
        self.pitch_down_since = None
        self.episode_active = False
        self.phone_votes.clear()
        self.book_seen_in_episode = False
        self.writing_motion_seen = False
        self._last_hand_x = None

    def update_pitch(
        self,
        now: float,
        pitch_down: bool,
        is_typing: bool = False,
        paper_study: bool = False,
        idle_s: float = 0.0,
    ) -> tuple[bool, list[dict[str, Any]]]:
        """Update look-down episode state. Returns (should_sample_object_frame, info_events)."""
        events: list[dict[str, Any]] = []

        # Typing gate: ignore pitch signals while user is actively typing (last ~3s)
        if is_typing or not pitch_down:
            self.reset_episode()
            return False, events

        if self.pitch_down_since is None:
            self.pitch_down_since = now

        dur = now - self.pitch_down_since
        if dur < self.pitch_trigger_s:
            return False, events

        if not self.episode_active:
            self.episode_active = True
            self.last_episode_sample = 0.0

        # Pitch-only info event (suppressed when paper_study is True)
        if not paper_study and dur >= 4.5 and (now - self._last_looking_down_emit) > 25.0:
            self._last_looking_down_emit = now
            events.append({"event": "LOOKING_DOWN", "duration_s": round(dur, 1)})

        # ~3 min soft check when no book, no writing motion, and no keyboard/mouse activity
        if (
            not paper_study
            and dur >= self.soft_check_s
            and not self.book_seen_in_episode
            and not self.writing_motion_seen
            and idle_s >= self.soft_check_s
            and (now - self._last_soft_check_emit) > 180.0
        ):
            self._last_soft_check_emit = now
            events.append({"event": "SOFT_CHECK", "reason": "sustained_look_down"})

        should_sample = (now - self.last_episode_sample) >= self.episode_interval_s
        if should_sample:
            self.last_episode_sample = now
        return should_sample, events

    def feed_detections(
        self,
        now: float,
        detections: list[Detection],
        hand_in_lower: bool = False,
        hand_x: float = 0.0,
    ) -> list[dict[str, Any]]:
        """Temporally vote on object detections; emit PHONE_ALERT only on positive evidence."""
        events: list[dict[str, Any]] = []
        if hand_in_lower and self._last_hand_x is not None and abs(hand_x - self._last_hand_x) > 0.025:
            self.writing_motion_seen = True
        if hand_in_lower:
            self._last_hand_x = hand_x

        has_phone = any(
            d.label == "cell phone" and d.confidence >= self.phone_conf_thresh
            for d in detections
        )
        if any(d.label == "book" and d.confidence >= self.phone_conf_thresh for d in detections):
            self.book_seen_in_episode = True

        self.phone_votes.append(has_phone)
        required_k = max(2, self.phone_k - 1) if hand_in_lower else self.phone_k
        if sum(1 for v in self.phone_votes if v) >= required_k and (now - self._last_phone_emit) > 25.0:
            self._last_phone_emit = now
            events.append({
                "event": "PHONE_ALERT",
                "votes": sum(1 for v in self.phone_votes if v),
                "window": len(self.phone_votes),
                "hand_boost": hand_in_lower,
            })
        return events
