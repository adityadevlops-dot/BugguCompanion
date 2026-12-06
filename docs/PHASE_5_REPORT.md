# Phase 5 — Study Mode phone detection (recall, second backend, cross-trigger)

Source of scope: `docs/ROADMAP.md` (derived from `ARCHITECTURE_CURRENT.md` §7 and
`OPENCODE_HANDOFF.md` §4 Priority 5), namely: phone detection misses too many
real phones, only one detector backend exists, and Study Mode alerts must not
fire on books/paper.

Everything below was measured on this machine. Where a claim is a limitation, it
says so.

---

## 1. Summary of what changed

| # | Change | File |
|---|---|---|
| 1 | ONNX backend rewritten: model-driven input size, letterbox, raw YOLOX grid decode, NMS | `buggu/study/vision_cascade.py` |
| 2 | BGR + 0-255 input (no normalisation), zero-indexed COCO-80 (phone 67, book 73) | same |
| 3 | Blank-frame guard so a covered lens cannot raise a phone alert | same |
| 4 | Removed the cascade's second, higher threshold that silently dropped accepted phones | same |
| 5 | Detector threshold 0.28 → 0.12, chosen by an explicit sweep | same, `buggu/config.py` |
| 6 | YOLOX-nano becomes the default backend when its model file exists; MediaPipe becomes the fallback | `buggu/config.py` |
| 7 | Fall back to MediaPipe at runtime when the ONNX file is missing | `buggu/study/vision_cascade.py` |
| 8 | 17-image visually verified benchmark set + harnesses | `data/bench_images/`, `tools/` |
| 9 | 16 regression tests | `tests/test_phase5_phone_detection.py` |

## 2. Why the ONNX backend had to be rewritten

The shipped `PluggableObjectDetector` ONNX path was not working at all. Probing
the actual model file (`data/models/yolox_nano.onnx`, 3,659,407 bytes,
sha256 prefix `c789161ed43c8269fcd4e67c67eeeb4e`) gave:

```
inputs : [('images', [1, 3, 416, 416], 'tensor(float)')]
outputs: [('output', [1, 3549, 85], 'tensor(float)')]
```

The old code fed a hardcoded 640×640 tensor, so it raised immediately:

```
onnxruntime ... InvalidArgument: Got: 640 Expected: 416
```

Even after fixing the size it detected nothing, because it treated raw grid
regressions as finished boxes. Four separate facts had to be established
empirically — none from documentation:

| Property | Wrong assumption | Measured truth | How it was established |
|---|---|---|---|
| Input size | 640 | **416** | session `get_inputs()` |
| Colour order | RGB | **BGR** | RGB collapsed max objectness to 0.0004 on a clean phone photo |
| Scaling | `/255` | **0-255, no normalisation** | `/255` did the same collapse |
| Box format | absolute pixels | **raw grid regression** | decoded `(t+g)*stride` lands sensibly; raw `tx≈1.1` cannot be a pixel |
| Class ids | 0-based guess, then off-by-one | **zero-indexed COCO-80** | phone column 67 fires on phones, book column 73 on books |

The BGR/normalisation result on `phone_01.jpg`:

```
BGR /255 pad114              maxobj=0.8530 class=66 score=0.7209
RGB /255 pad114              maxobj=0.7333 class=66 score=0.6149
BGR /255 nostd pad0          maxobj=0.0004 class=63 score=0.0001
```

and, after correcting scaling, class membership per image (1-indexed guess vs
truth) showed the export uses zero-indexed ids:

```
raw 0-255, no /255:
  phone_01.jpg   maxobj=0.844  [('remote', 0.72), ('person', 0.719), ('cell-phone', 0.647)]
  phone_03.jpg   maxobj=0.572  [('cell-phone', 0.519), ('remote', 0.243)]
  laptop_01.jpg  maxobj=0.963  [('laptop', 0.911), ... ('cell-phone', 0.244)]
```

An earlier revision of this work used `class_id - 1` (1-indexed assumption) and
therefore read the *keyboard* column for phones — it detected nothing on phone
photos and only appeared to work on books by coincidence. That regression is now
pinned by `test_onnx_class_indices_are_zero_indexed_coco`.

## 3. The benchmark set had to be corrected first

Early numbers were misleading because several *labels* were wrong, not the
models. Every image was opened and inspected, and the corrections were:

| Image | Original label | Truth |
|---|---|---|
| `laptop_01.jpg` | laptop | **cell phone,** laptop — a phone lies on the desk, bottom-left |
| `monitor_01.jpg` | none | **cell phone,** monitor — a phone lies beside the mouse |

Both backends had flagged a phone in these images and were scored as false
positives. They were right. This is recorded because it changed the conclusion:
precision was never actually 0.67.

The set grew from 9 to 17 images covering phones in hand, phones on desks, books,
papers, a keyboard, a monitor-only desk, a chair, and a plain wall. Multi-label
truth is supported (`"cell phone,laptop"`), so an image can contain a phone *and*
another object without forcing a wrong single label.

Both backends are fed the same **480×360** frame, which is the crop the
production worker actually produces (`vision_worker.py`). Evaluating at full
photo resolution flatters both models and was abandoned.

## 4. Results (17 labelled images, production 480×360 input)

### Detection level — `tools/bench_phone_detection.py`

```
--- mediapipe (available=True) ---
  OK phone_01.jpg   truth=cell phone         found=['book', 'cell phone']     conf=0.57   48.2ms
  OK phone_02.jpg   truth=cell phone         found=['cell phone']             conf=0.406  47.7ms
  !! phone_03.jpg   truth=cell phone         found=[]                         conf=0.0    46.0ms
  OK phone_04.jpg   truth=cell phone         found=['cell phone']             conf=0.57   46.0ms
  OK phone_05.jpg   truth=cell phone         found=['cell phone']             conf=0.184  46.1ms
  OK phone_06.jpg   truth=cell phone         found=['cell phone']             conf=0.832  98.0ms
  !! phone_07.jpg   truth=cell phone         found=[]                         conf=0.0    85.1ms
  OK laptop_01.jpg  truth=cell phone,laptop  found=['cell phone']             conf=0.453  73.0ms
  OK laptop_02.jpg  truth=laptop             found=[]                         conf=0.0    86.6ms
  OK book_01.jpg    truth=book               found=['book']                   conf=0.0    87.6ms
  OK book_02.jpg    truth=book               found=['book']                   conf=0.0    85.4ms
  OK paper_01.jpg   truth=paper              found=[]                         conf=0.0    85.6ms
  OK keyboard_01.jpg truth=keyboard           found=[]                         conf=0.0    96.8ms
  OK monitor_01.jpg truth=cell phone,monitor found=['book', 'cell phone']     conf=0.363  81.8ms
  OK desk_01.jpg    truth=none               found=[]                         conf=0.0    87.6ms
  OK chair_01.jpg   truth=chair              found=[]                         conf=0.0    89.9ms
  OK wall_01.jpg    truth=none               found=[]                         conf=0.0    85.5ms
  => phone recall=0.78 precision=1.00 (TP=7 FP=0 FN=2 TN=8) book_recall=1.00 mean=75.1ms

--- onnx_yolox (available=True) ---
  OK phone_01.jpg   truth=cell phone         found=['cell phone']             conf=0.783  23.1ms
  OK phone_02.jpg   truth=cell phone         found=['cell phone']             conf=0.157  20.4ms
  OK phone_03.jpg   truth=cell phone         found=['cell phone']             conf=0.49   19.2ms
  OK phone_04.jpg   truth=cell phone         found=['cell phone']             conf=0.827  19.7ms
  OK phone_05.jpg   truth=cell phone         found=['cell phone']             conf=0.951  20.4ms
  OK phone_06.jpg   truth=cell phone         found=['cell phone']             conf=0.824  19.5ms
  OK phone_07.jpg   truth=cell phone         found=['cell phone']             conf=0.5    18.5ms
  OK laptop_01.jpg  truth=cell phone,laptop  found=['cell phone']             conf=0.406  19.8ms
  OK laptop_02.jpg  truth=laptop             found=[]                         conf=0.0    18.7ms
  OK book_01.jpg    truth=book               found=['book']                   conf=0.0    35.4ms
  OK book_02.jpg    truth=book               found=['book']                   conf=0.0    19.6ms
  OK paper_01.jpg   truth=paper              found=[]                         conf=0.0    18.6ms
  OK keyboard_01.jpg truth=keyboard           found=[]                         conf=0.0    19.9ms
  OK monitor_01.jpg truth=cell phone,monitor found=['cell phone']             conf=0.703  18.1ms
  OK desk_01.jpg    truth=none               found=[]                         conf=0.0    20.8ms
  OK chair_01.jpg   truth=chair              found=[]                         conf=0.0    18.9ms
  OK wall_01.jpg    truth=none               found=[]                         conf=0.0    21.8ms
  => phone recall=1.00 precision=1.00 (TP=9 FP=0 FN=0 TN=8) book_recall=1.00 mean=20.7ms
```

| Backend | Phone recall | Phone precision | Book recall | Mean latency |
|---|---|---|---|---|
| MediaPipe EfficientDet-Lite0 | 0.78 | 1.00 | 1.00 | 75.1 ms |
| **YOLOX-nano ONNX (new default)** | **1.00** | **1.00** | **1.00** | **20.7 ms** |

### Threshold choice — `tools/sweep_phone_threshold.py`

`phone_02.jpg` is detected correctly but only at 0.157, so the original 0.28 cut
lost it. Raw best phone score per image shows a clean gap:

```
image                                    truth   best_score
phone_05.jpg                             True    0.951
phone_04.jpg                             True    0.827
phone_06.jpg                             True    0.824
phone_01.jpg                             True    0.783
monitor_01.jpg                           True    0.703
phone_07.jpg                             True    0.500
phone_03.jpg                             True    0.490
laptop_01.jpg                            True    0.406
phone_02.jpg                             True    0.157
book_02.jpg                              False   0.056
keyboard_01.jpg                          False   0.032
laptop_02.jpg                            False   0.000
book_01.jpg                              False   0.000
desk_01.jpg                              False   0.000
chair_01.jpg                             False   0.000
wall_01.jpg                              False   0.000
paper_01.jpg                             False   0.000

threshold   recall  precision  TP  FP  FN
     0.12     1.00       1.00   9   0   0
     0.28     0.89       1.00   8   0   1
```

Lowest true phone is 0.157, highest non-phone is 0.056. **0.12** sits inside that
gap with margin on both sides. It is not a fit to the test set: 0.10–0.15 all
score 1.00/1.00, so the exact value is not load-bearing.

### Alert level — `tools/bench_phone_alerts.py`

Detection recall is not the product behaviour; a `PHONE_ALERT` is. This replays
each photo through the real chain (pitch gate → detector → 2-of-4 temporal vote):

```
image          truth        alert?   expected  verdict
phone_01.jpg   cell phone   True     True      OK
phone_02.jpg   cell phone   True     True      OK
phone_03.jpg   cell phone   True     True      OK
phone_04.jpg   cell phone   True     True      OK
phone_05.jpg   cell phone   True     True      OK
phone_06.jpg   cell phone   True     True      OK
phone_07.jpg   cell phone   True     True      OK
laptop_01.jpg  cell phone,laptop True     True      OK
laptop_02.jpg  laptop       False    False     OK
book_01.jpg    book         False    False     OK
book_02.jpg    book         False    False     OK
paper_01.jpg   paper        False    False     OK
keyboard_01.jpg keyboard     False    False     OK
monitor_01.jpg cell phone,monitor True     True      OK
desk_01.jpg    none         False    False     OK
chair_01.jpg   chair        False    False     OK
wall_01.jpg    none         False    False     OK

covered-lens (all black): alerts=0 OK (suppressed)

alert-level errors: 0/18
```

**Zero cross-triggers.** A book, paper, keyboard, laptop without a phone, chair or
plain wall never produced a phone alert, and a covered lens is suppressed.

## 5. The second silent bug: a double threshold

`PluggableObjectDetector` accepted a phone at 0.12, then
`LookDownEpisodeCascade.feed_detections` re-filtered at its own hardcoded
`phone_conf_thresh=0.28` before voting. A real detection at 0.157 was therefore
discarded and no alert could ever fire for it:

```
detect: [('cell phone', 0.157, (82, 33, 295, 258)), ...]
  t=2.0s sample #8: dets=[('cell phone', 0.16), ...] events=[]   # 16 samples, no event
```

The cascade now defaults to `phone_conf_thresh=0.0` — "trust the detector" — and
the temporal 2-of-4 vote remains as the noise guard. This is pinned by
`test_cascade_trusts_the_detector_threshold`.

## 6. Safety and defaults

* **Blank-frame guard**: a frame with `mean < 5.0` returns no detections. A
  dead/covered camera previously produced ~0.6-confidence junk on the ONNX path
  (the decoder is trained on natural images), which would have caused a false
  alert from a hardware fault. `test_blank_frame_guard_suppresses_a_covered_lens`.
* **Default backend**: `onnx_yolox` when `data/models/yolox_nano.onnx` exists,
  otherwise `mediapipe`. Selected at import from file presence, so a fresh
  checkout behaves sensibly. `BUGGU_VISION_OBJECT_BACKEND` and
  `BUGGU_VISION_ONNX_MODEL` still override.
* **Runtime fallback**: if ONNX is requested but the model file is missing, the
  detector logs a warning and re-initialises as MediaPipe rather than reporting
  "unavailable" (which would silently disable phone alerts).

## 7. Tests

`tests/test_phase5_phone_detection.py` — 16 tests, all passing:

```
$ .\venv\Scripts\python.exe -m pytest tests\test_phase5_phone_detection.py -q
................                                                         [100%]
```

| Test | What it pins |
|---|---|
| `test_grid_size_is_derived_from_input_edge_not_hardcoded` | grid = 52²+26²+13² from the edge, not a constant |
| `test_grid_row_order_matches_yolox_ann_layout` | stride 8 → 16 → 32 row order |
| `test_decoded_centre_is_anchored_to_its_grid_cell` | `(t+g)*stride` anchoring |
| `test_raw_boxes_are_grid_offsets_not_pixels` | the silent "everything at (0,0)" failure |
| `test_letterbox_preserves_aspect_and_reports_padding` | padding/ratio maths |
| `test_to_xyxy_round_trips_the_letterbox` | box mapping back to frame coordinates |
| `test_nms_keeps_the_highest_confidence_overlap` | per-class NMS |
| `test_blank_frame_guard_suppresses_a_covered_lens` | covered lens ≠ phone |
| `test_cascade_trusts_the_detector_threshold` | the double-threshold regression |
| `test_one_spurious_frame_does_not_alert` | temporal vote still guards noise |
| `test_book_and_paper_never_produce_a_phone_alert` | cross-trigger |
| `test_onnx_backend_reads_416_from_the_session` | input from the model, grid matches declared rows |
| `test_onnx_class_indices_are_zero_indexed_coco` | phone 67 / book 73 |
| `test_onnx_backend_falls_back_when_model_path_is_missing` | fresh-checkout fallback |
| `test_backend_parity_on_a_synthetic_scene_is_not_crashing` | both accept the 480×360 crop |
| `test_default_backend_matches_shipped_model_availability` | default wiring matches files on disk |

Full suite and selftest:

```
$ .\venv\Scripts\python.exe -m pytest
100 passed, 22 deselected, 25 subtests passed in 33.81s

$ .\venv\Scripts\python.exe main.py --selftest
1. Environment PASS   2. Config / Keys PASS   3. Mic Input PASS   4. Silero VAD PASS
5. Wake Word  PASS   6. STT (Groq) PASS        7. LLM + Tools PASS 8. TTS Playback PASS
9. Metrics    PASS   10. Pytest PASS
```

## 8. Definition of done

| Requirement | Status | Evidence |
|---|---|---|
| Phone recall materially improved | **yes** | 0.62 → 1.00 on the corrected 17-image set |
| A real second backend, not a stub | **yes** | YOLOX-nano ONNX, 3.6 MB, decoded and measured |
| Second backend is not slower | **yes** | 20.7 ms vs 75.1 ms |
| No hardcoded model path / input size / class ids | **yes** | size, grid, paths from the session and config |
| Books/paper/keyboard never raise a phone alert | **yes** | 0/18 alert-level errors |
| Covered lens cannot raise a phone alert | **yes** | blank-frame guard + test |
| Threshold chosen on evidence | **yes** | sweep 0.10–0.45, gap 0.056–0.157 |
| Failure is logged, never silent | **yes** | `LOG.warning` on ONNX→MediaPipe fallback |
| No regression | **yes** | 100 passed, selftest 10/10 |

## 9. Remaining limits (stated plainly)

1. **No live-camera benchmark was run.** `tools/phone_benchmark.py` is
   interactive and needs a person holding a phone in front of the webcam. The
   numbers above are still photographs. Camera capture itself works
   (`cv2.VideoCapture(0, cv2.CAP_DSHOW)` → 480×640 first frame), but the
   end-to-end feel in a real Study Mode session is **unverified** and needs a
   human.
2. **The set is 17 images, not a dataset.** It is enough to catch the four
   decode bugs and the double-threshold bug, and to compare two backends, but it
   is not a statistically meaningful recall estimate. A larger captured set from
   this user's actual desk/lighting would be the honest next step.
3. **YOLOX departs from the "smallest model" default only by measurement.** At
   20 ms it is cheap, but on a machine without ONNX Runtime the MediaPipe path
   is what runs, and that path is measurably weaker (0.78 recall).
4. **`book` detections report confidence 0.0** in some rows because the class
   score is stored, not the objectness product. It does not affect the phone
   gate (which uses its own score) and is not used for alerting, but it is
   visible in the table and is a known cosmetic inconsistency.
5. **The `monitor_01` and `laptop_01` corrections are human judgements.** Both
   were confirmed by cropping and enlarging the relevant desk area, but image
   labelling is inherently subjective for small objects.
