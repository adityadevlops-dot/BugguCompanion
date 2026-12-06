# Models

Model weights are **not** committed. They are downloaded and SHA-256 verified by
`tools/fetch_models.py`:

```
python tools/fetch_models.py            # download anything missing
python tools/fetch_models.py --check    # verify what is on disk, download nothing
python tools/fetch_models.py --force    # re-download even when valid
```

`--check` is the honest gate: it exits 1 and names each missing or corrupt file,
and never touches the network. A digest mismatch is a hard failure — the bytes
are not the model this project was tested with, so they are not installed.

| File | Behaviour it enables | Size |
|---|---|---|
| `silero_vad.onnx` | **required** — VAD, wake-phrase boundaries, speech gate | 2.1 MB |
| `face_landmarker.task` | avatar / attention tracking | 3.6 MB |
| `hand_landmarker.task` | Study Mode hand landmarks | 7.5 MB |
| `efficientdet_lite0.tflite` | MediaPipe phone/book detector (fallback) | 4.4 MB |
| `yolox_nano.onnx` | Study Mode phone detector (default ONNX backend) | 3.5 MB |
| `wespeaker_resnet34.onnx` | speaker verification embeddings | 25.3 MB |

`efficientdet_lite0.tflite` is the **int8** build. The float32 and float16 builds
of the same model are different files with different digests; only int8 matches
what the shipped config was tested against.

## The wake word is not in this directory

The offline wake gate uses `faster-whisper` `base.en`, which is a CTranslate2
model directory in the Hugging Face cache, not a loose file. `fetch_models.py`
downloads it through `faster_whisper.utils.download_model()` so the cache layout
is correct, then checks `model.bin` against a pinned SHA-256.

Without it the app still runs — the wake ladder falls back to the hotkey and the
orb click — and `python main.py --selftest` says so on layer 5 instead of failing
silently.

## Deliberately not here

* `data/models/kws/` (sherpa KWS weights) — deleted. Nothing loaded them; see
  `docs/DECISIONS.md`.
* `data/models/vosk/` — unused by every code path. Left on disk only because
  deleting 70 MB is the owner's decision.
* `hey_buggu_windows.ppn` — a Porcupine keyword file cannot be redistributed;
  it is generated per Picovoice account and only used when a key is present.

See `docs/PREREQUISITES.md` for the full first-run sequence.
