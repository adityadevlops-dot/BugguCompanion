# Models

Model weights are **not** committed. They are downloaded with
`tools/fetch_models.py`, which verifies every file by SHA-256.

```
python tools/fetch_models.py            # download anything missing
python tools/fetch_models.py --check    # verify what is on disk, download nothing
```

| File | Behaviour it enables | Size |
|---|---|---|
| `silero_vad.onnx` | VAD, wake-phrase boundaries, speech-likeness gate | 2.1 MB |
| `face_landmarker.task` | avatar / attention tracking | 3.6 MB |
| `efficientdet_lite0.tflite` | MediaPipe object detector (fallback) | 4.4 MB |
| `yolox_nano.onnx` | Study Mode phone detector (default backend) | 3.5 MB |
| `wespeaker_resnet34.onnx` | speaker verification embeddings | 25.3 MB |

The wake word additionally needs `faster-whisper` `base.en` in the
Hugging Face cache (~138 MB). That one is a Python package cache, not a file in
this directory; `tools/fetch_models.py` fetches it through `faster-whisper`
itself so the layout stays correct.

`hand_landmarker.task` is fetched but is not yet used by any code path — it is
listed so the set is complete when hand tracking lands.

See `docs/MIGRATION.md` for the full first-run sequence.
