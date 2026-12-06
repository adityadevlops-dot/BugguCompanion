# Prerequisites

Everything Buggu needs that `pip install` does **not** provide.

---

## 1. Python

* **Python 3.13** (developed on 3.13.12, Windows 11 x64). 3.11+ should work; the
  binary wheels below are the thing that actually constrains you.
* A virtual environment. `scripts/setup_venv.ps1` creates one at `venv\`.
* `PYTHONPATH` set to the project root when you launch outside pytest. The
  launcher `Start_Buggu.bat` and the setup script both do this for you.

## 2. Python packages

```powershell
pip install -r requirements.txt
```

Runtime only. Add the test tooling with:

```powershell
pip install -r requirements-dev.txt
```

## 3. Model weights

Six files in `data/models/` plus one Hugging Face cache entry. Both halves are
downloaded and SHA-256 verified by one command:

```powershell
python tools/fetch_models.py
```

| What | Where it ends up | Size | Needed for |
|---|---|---|---|
| `silero_vad.onnx` | `data/models/` | 2.1 MB | **required** — VAD, wake boundaries, speech gate |
| `face_landmarker.task` | `data/models/` | 3.6 MB | avatar / attention tracking |
| `hand_landmarker.task` | `data/models/` | 7.5 MB | Study Mode hand landmarks |
| `efficientdet_lite0.tflite` | `data/models/` | 4.4 MB | MediaPipe phone/book detector fallback |
| `yolox_nano.onnx` | `data/models/` | 3.5 MB | Study Mode phone detector (default) |
| `wespeaker_resnet34.onnx` | `data/models/` | 25.3 MB | speaker verification |
| `faster-whisper base.en` | HF cache (`%USERPROFILE%\.cache\huggingface`) | 138 MB | **required for hands-free wake** |

### Why `base.en` is called out separately

`base.en` is not a loose file — it is a CTranslate2 model directory that
`faster-whisper` looks up through the Hugging Face cache. Putting a
hand-downloaded `model.bin` in `data/models/` would not be found. So
`tools/fetch_models.py` calls `faster_whisper.utils.download_model("base.en")`,
which writes the correct cache layout, then verifies the resulting `model.bin`
by SHA-256 (`2a166925…e2ef`, 145,216,508 bytes).

If the door is closed ("network error for …", "could not download from Hugging
Face"), the app still starts: the wake ladder falls back to the hotkey and the
orb click. `python main.py --selftest` will say so on layer 5 instead of failing
silently.

The model can also be fetched by hand if you must:

```powershell
python -c "from faster_whisper.utils import download_model; print(download_model('base.en'))"
```

## 4. Windows-specific bits

| Requirement | Why |
|---|---|
| **Microphone** (16 kHz mono capable) | capture; WASAPI `auto_convert` handles conversion |
| **Speakers** | TTS playback |
| A **SAPI voice** (David or Zira ship with Windows) | two live test suites synthesise reference speech |
| **Brave** *or* Chrome | PWA/app control, extension bridge |
| **WhatsApp Desktop** | UIA chat automation (WhatsApp Web is the fallback) |

Nothing here is installed by pip, and none of it needs admin rights.

## 5. Optional services

| Variable | Unlocks | Without it |
|---|---|---|
| `GROQ_API_KEY` | LLM + Whisper STT fallback | app starts, but cannot think or transcribe |
| `DEEPGRAM_API_KEY` | primary STT | Groq Whisper is used instead |
| `GEMINI_API_KEY` | screen understanding | vision features degrade |
| `PICOVOICE_ACCESS_KEY` + `hey_buggu_windows.ppn` | Porcupine wake | offline Whisper wake is used |
| `YOUTUBE_API_KEY` | YouTube Data API search | `yt-dlp` `ytsearch` (~1.8 s) is used |

Keys belong in **Windows Credential Manager** (service `BugguAI`), not in
`.env`. `python tools/migrate_env_to_keyring.py` moves them there; see
`docs/PHASE_7_REPORT.md`.

## 6. Verify the install

```powershell
python main.py --selftest
python tools/fetch_models.py --check
```

`--selftest` prints one line per layer and names any missing model file. `--check`
verifies digests without touching the network.

## 7. Optional security maintenance

```powershell
python tools/scrub_logs.py              # scan logs for leaked keys and PII (read-only)
python tools/scrub_logs.py --list       # name files that should be deleted
python main.py --housekeep              # show logs older than the retention window
python main.py --housekeep --apply      # delete them (data directory only)
```

Log retention defaults to 7 days (`BUGGU_LOG_RETENTION_DAYS` overrides it).
See `docs/SECRETS_NOTES.md` for when a finding means a key must be rotated.
