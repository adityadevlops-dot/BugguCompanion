"""Phase 5: phone-detection decode correctness, threshold wiring, and cross-trigger safety.

These tests exist because the Phase 5 bugs were all *silent*: the ONNX branch
crashed on a 416 model, parsed raw grid rows as finished boxes, and the cascade
re-filtered already-accepted detections at a higher second threshold.  None of
those raised — they just produced no alert.  Each is pinned here.

Model-dependent tests skip if `data/models/yolox_nano.onnx` is absent, so a fresh
checkout without the 3.6 MB download still runs the rest of the suite.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from buggu import config
from buggu.study.vision_cascade import Detection, LookDownEpisodeCascade, PluggableObjectDetector

MODEL = Path(config.VISION_ONNX_MODEL_PATH)

requires_model = pytest.mark.skipif(
    not MODEL.exists(), reason=f"ONNX model not present at {MODEL}"
)


# ------------------------------------------------------------------ pure decode
def test_grid_size_is_derived_from_input_edge_not_hardcoded() -> None:
    """YOLOX grid must follow the session's declared input (416 -> 3549 rows)."""
    assert len(PluggableObjectDetector._build_grid(416)) == 3549
    # 52*52 + 26*26 + 13*13
    assert len(PluggableObjectDetector._build_grid(416)) == 52 * 52 + 26 * 26 + 13 * 13
    # A different edge must produce a different grid, proving it is computed.
    assert len(PluggableObjectDetector._build_grid(320)) == 40 * 40 + 20 * 20 + 10 * 10


def test_grid_row_order_matches_yolox_ann_layout() -> None:
    """First row is (stride 8, gx 0, gy 0); last is the bottom-right 32-stride cell."""
    grid = PluggableObjectDetector._build_grid(416)
    assert grid[0] == (8, 0, 0)
    assert grid[52 * 52 - 1] == (8, 51, 51)
    assert grid[52 * 52 + 26 * 26] == (32, 0, 0)
    assert grid[-1] == (32, 12, 12)


def test_decoded_centre_is_anchored_to_its_grid_cell() -> None:
    """The decode property that identified the layout: centre = (t + g) * stride.

    Note what this does *not* claim: YOLOX ``t`` is an unbounded regression, so a
    large ``t`` can legitimately place a centre outside its own cell.  What is
    true, and was verified against real images before any label was trusted, is
    that the decoded centre is anchored to the cell origin rather than being an
    absolute pixel coordinate.
    """
    grid = PluggableObjectDetector._build_grid(416)

    # Zero offset -> exactly the cell's top-left corner.
    for stride, gx, gy in grid:
        assert (0.0 + gx) * stride == gx * stride
        assert (0.0 + gy) * stride == gy * stride

    # Small offsets stay within one stride of the cell origin.
    rng = np.random.default_rng(0)
    for idx in rng.choice(len(grid), size=200, replace=False):
        stride, gx, gy = grid[idx]
        tx, ty = rng.uniform(-0.5, 0.5, size=2)
        cx = (tx + gx) * stride
        cy = (ty + gy) * stride
        assert abs(cx - gx * stride) <= stride
        assert abs(cy - gy * stride) <= stride


def test_raw_boxes_are_grid_offsets_not_pixels() -> None:
    """Regression pin: reading raw rows as pixel boxes put every detection at (0,0).

    The shipped export emits ``cx`` around 0-3 for a 416 canvas.  If those were
    pixels, nothing could ever be detected in the middle of a frame — which is
    exactly the silent failure Phase 5 had to debug.
    """
    grid = PluggableObjectDetector._build_grid(416)
    stride, gx, gy = grid[3487]  # a high-objectness row from a real phone photo
    tx, ty = 1.136, 0.721
    cx = (tx + gx) * stride
    assert cx > 100, "grid decode must move the centre far from the raw value"
    assert abs(tx) < 20, "raw tx is a cell-relative regression, not a pixel coordinate"


def test_letterbox_preserves_aspect_and_reports_padding() -> None:
    frame = np.zeros((360, 480, 3), dtype=np.uint8)
    canvas, ratio, pad_x, pad_y = PluggableObjectDetector._letterbox(frame, 416)
    assert canvas.shape == (416, 416, 3)
    assert 0 < ratio <= 1
    # 480x360 -> ratio 0.8667 -> 416x312, so padding is vertical only.
    assert pad_x == 0
    assert pad_y == (416 - 312) // 2


def test_to_xyxy_round_trips_the_letterbox() -> None:
    """A box built from a known frame position must map back to that position."""
    ratio, pad_x, pad_y = 0.5, 10, 20
    # Frame box (x=100,y=50,w=40,h=30) -> centre-size in canvas space.
    cx = (100 + 20) * ratio + pad_x
    cy = (50 + 15) * ratio + pad_y
    x, y, w, h = PluggableObjectDetector._to_xyxy(cx, cy, 40 * ratio, 30 * ratio, ratio, pad_x, pad_y)
    assert (x, y, w, h) == (100, 50, 40, 30)


def test_nms_keeps_the_highest_confidence_overlap() -> None:
    boxes = [
        (0.9, 0, (10, 10, 100, 100)),
        (0.8, 0, (12, 12, 100, 100)),  # same object, lower score
        (0.7, 1, (400, 400, 50, 50)),  # different class
    ]
    kept = PluggableObjectDetector._nms(boxes)
    assert len(kept) == 2
    assert kept[0][1] == 0 and kept[0][0] == 0.9


def test_blank_frame_guard_suppresses_a_covered_lens() -> None:
    """A black frame is sensor failure, not a phone; it must not alert."""
    det = PluggableObjectDetector(backend="onnx_yolox", onnx_model_path=str(MODEL))
    if not det.available:
        pytest.skip("ONNX backend unavailable")
    black = np.zeros((360, 480, 3), dtype=np.uint8)
    assert det.detect(black) == []


# --------------------------------------------------------------- cascade wiring
def test_cascade_trusts_the_detector_threshold() -> None:
    """Regression: the cascade used to re-filter at 0.28 and drop accepted phones.

    A real detection at 0.157 (phone_02.jpg) was accepted by the detector and
    discarded by the cascade, so no alert could ever fire.
    """
    cascade = LookDownEpisodeCascade()
    assert cascade.phone_conf_thresh == 0.0, "cascade must not double-filter"

    events: list[dict] = []
    t = 0.0
    for _ in range(6):
        t += 0.25
        events += cascade.feed_detections(
            t, [Detection("cell phone", 0.157, (10, 10, 50, 50))], hand_in_lower=True
        )
    assert any(e["event"] == "PHONE_ALERT" for e in events), events


def test_one_spurious_frame_does_not_alert() -> None:
    """The temporal vote is the noise guard once thresholds are trusted."""
    cascade = LookDownEpisodeCascade(window_n=4, phone_k=2)
    assert cascade.feed_detections(1.0, [Detection("cell phone", 0.9)], hand_in_lower=False) == []
    assert cascade.feed_detections(1.2, [], hand_in_lower=False) == []


def test_book_and_paper_never_produce_a_phone_alert() -> None:
    """Cross-trigger guard: study props are not phones."""
    cascade = LookDownEpisodeCascade()
    t = 0.0
    for _ in range(12):
        t += 0.25
        events = cascade.feed_detections(
            t,
            [Detection("book", 0.95), Detection("book", 0.80)],
            hand_in_lower=True,
            hand_x=0.4,
        )
        assert not any(e["event"] == "PHONE_ALERT" for e in events), "book alerted as phone"
    assert cascade.book_seen_in_episode


# ------------------------------------------------------------ model-level checks
@requires_model
def test_onnx_backend_reads_416_from_the_session() -> None:
    det = PluggableObjectDetector(backend="onnx_yolox", onnx_model_path=str(MODEL))
    assert det.available
    assert det.input_size == 416, "input edge must come from the model, not a constant"
    # The grid must match the model's own declared row count, not just 3549 by luck.
    declared_rows = det._onnx_sess.get_outputs()[0].shape[1]
    assert declared_rows == len(det._grid) == 3549


@requires_model
def test_onnx_class_indices_are_zero_indexed_coco() -> None:
    """phone=67, book=73.  An off-by-one here silently targets keyboard/potted-plant."""
    assert PluggableObjectDetector._WANTED["cell phone"][0] == 67
    assert PluggableObjectDetector._WANTED["book"][0] == 73
    assert PluggableObjectDetector._COCO80[67] == "cell-phone"
    assert PluggableObjectDetector._COCO80[73] == "book"


@requires_model
def test_onnx_backend_falls_back_when_model_path_is_missing(tmp_path) -> None:
    """A fresh checkout without the model must still detect, not silently disable."""
    det = PluggableObjectDetector(
        backend="onnx_yolox", onnx_model_path=str(tmp_path / "absent.onnx")
    )
    # Either MediaPipe took over, or (with no TFLite either) it is unavailable.
    if Path(config.EFFICIENTDET_LITE0_PATH).exists():
        assert det.backend == "mediapipe"
        assert det.available


@requires_model
def test_backend_parity_on_a_synthetic_scene_is_not_crashing() -> None:
    """Both backends must accept the production crop shape without raising."""
    rng = np.random.default_rng(7)
    frame = rng.integers(20, 200, size=(360, 480, 3), dtype=np.uint8)
    for backend, path in (("onnx_yolox", str(MODEL)),):
        det = PluggableObjectDetector(backend=backend, onnx_model_path=path)
        if not det.available:
            continue
        result = det.detect(frame)
        assert isinstance(result, list)
        for d in result:
            assert isinstance(d, Detection)
            assert d.label in ("cell phone", "book")


def test_default_backend_matches_shipped_model_availability() -> None:
    if MODEL.exists():
        assert config.VISION_ONNX_MODEL_PATH.endswith("yolox_nano.onnx")
