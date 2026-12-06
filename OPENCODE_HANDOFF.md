# Buggu AI Desktop Companion — Detailed OpenCode Handoff & Refinement Report

> **Workspace Path on Desktop:** `C:\Users\adity\Desktop\buggu`  
> **Runtime:** Windows 11, Python 3.13 (`.\venv\Scripts\python.exe`), PySide6 6.12, OpenCV + MediaPipe, Win32/WinRT, Encrypted SQLite + `sqlite-vec`

---

## 1. Project Vision & Objective (Hum Kya Chahte Hain)
**Buggu** ek **local-first, voice-first Windows 11 AI Desktop Companion** hai jo natural **Hinglish (Roman / Devanagari / Urdu)** samajhta hai aur screen par ek borderless 2D full-body avatar ke roop mein float karta hai.

Hamara core goal hai ki Buggu **reliably, fast, aur bina atakne ke** yeh saare real-world workflows execute kare:
1. **Strict, Smart Study Mode:** Voice se task + timer confirm kare, webcam + active window + browser tab + SMTC media monitor kare, **sahi distraction par sahi alag alert** bole (YouTube -> *"YouTube mat chalao"*, Phone -> *"Phone mat chalao"*, Eyes closed/Sleep -> *"So mat"*, Yawn -> *"Yawn mat karo"*, Screen se gayab -> *"Padhne wapas baitho"*), false positives kam rakhe, aur session summary + Focus Score store kare.
2. **Fast App, Media & Note Automation:** Study plan / notes banake **Downloads** mein `.txt` save kare aur seedha **Notepad** mein khole; YouTube / Spotify fast play kare; Google Meet join kare; WhatsApp par chat open, message send (confirmation ke saath), aur voice/video call start kare.
3. **Clean, Non-Intrusive 2D UI:** Transparent full-body floating avatar (`assets/buggu_avatar.png`), smooth drag, state glow, `Zzz` sleep mode, aur camera-on indicator.

---

## 2. Architecture & File Map

```text
buggu/
├── main.py                  # Entry point (--selftest, --selftest-pwa, --simulate-study, GUI)
├── Start_Buggu.bat          # One-click launcher using venv
├── requirements.txt         # Python dependencies
├── assets/
│   └── buggu_avatar.png     # Transparent 329x520 full-body 2D cutout
├── data/models/
│   ├── face_landmarker.task # MediaPipe FaceLandmarker
│   ├── efficientdet_lite0.tflite # MediaPipe ObjectDetector (cell phone, book)
│   └── silero_vad.onnx      # Silero VAD v5
├── extension/               # Brave MV3 WebSocket bridge extension
│   ├── manifest.json        # storage, alarms, webNavigation + optional_permissions: ["tabs"]
│   ├── background.js        # Pushes domain/category/videoId/isShorts/audible when study_active=true
│   ├── content.js           # YouTube/Spotify DOM actions (play/pause/skip ad/click result)
│   └── options.html / .js   # Token, port, & "Enable Study Tab Signals" button
├── buggu/
│   ├── config.py            # Paths, timeouts (THINKING_TIMEOUT_SEC=35.0), model & study config
│   ├── events.py            # State enum, EventType, TurnLogger
│   ├── audio_in.py          # WASAPI mic capture (16kHz)
│   ├── dsp.py               # Silero VAD + barge-in gating
│   ├── aec.py / loopback.py # LiveKit AEC3 + speaker loopback coherence gate
│   ├── stt.py               # Deepgram Nova-3 WS -> Groq Whisper Turbo/v3 fallback
│   ├── tts_out.py           # Edge-TTS streaming + pre-cached instant phrases + sounddevice
│   ├── ducking.py           # CoreAudio session ducking during speech
│   ├── orchestrator.py      # Asyncio state machine (IDLE/SLEEPING/LISTENING/THINKING/SPEAKING/FOLLOWUP/ALERT)
│   ├── llm_router.py        # Multi-provider hedging (groq-fast -> groq -> groq-qwen -> gemini)
│   ├── llm.py               # Fast-paths (try_fast_path), tool filtering, streaming tool execution
│   ├── tools.py             # 50 tools + TOOL_RISK_TIERS (100% classified)
│   ├── file_tools.py        # Safe file ops (write_file_safe, Downloads/Desktop/Documents)
│   ├── browser_ctrl.py      # Brave PWA / extension / SMTC YouTube control & Meet
│   ├── spotify_api.py       # Spotify Web API + fallback
│   ├── whatsapp_ctrl.py     # WhatsApp Desktop UIA + WhatsApp Web fallback
│   ├── pwa_identity.py      # AUMID / .lnk / HWND resolution for Brave PWAs
│   ├── screen_reader.py     # UIA + Vision screen reading
│   ├── memory.py            # Encrypted SQLite + sqlite-vec + Study Mode tables
│   ├── nlu_normalize.py     # Roman/Devanagari/Urdu Hinglish normalizer
│   ├── proactive.py         # Background reminders + StudyManager event-driven wiring
│   ├── vision.py            # VisionMonitor subprocess socket client
│   ├── vision_worker.py     # Separate-process FaceLandmarker + ObjectDetector + OpenCV preview
│   ├── ui.py                # Borderless transparent 2D PySide6 UI + Study/Vision callbacks
│   └── study/               # Modular Study Mode package
│       ├── engine.py        # StudyManager state machine, Clock, 10s checkpoint/restore, commands
│       ├── checkin.py       # Deterministic Hinglish slot-filling dialog
│       ├── events.py        # ForegroundChanged, TabChanged, MediaChanged, VisionSignal, InputIdle
│       ├── win_events.py    # SetWinEventHook + SHQueryUserNotificationState + GetLastInputInfo
│       ├── smtc_events.py   # WinRT SessionManager media/playback/sessions events
│       ├── youtube_meta.py  # yt-dlp metadata-only fetcher & videoId cache
│       ├── classify.py      # 3-way classifier (STUDY / NEUTRAL / DISTRACTION / PENDING)
│       ├── policy.py        # 5-tier NudgePolicy, exponential backoff, 3/10min cap, learning
│       ├── vision_cascade.py# PluggableObjectDetector, HandPresenceDetector, LookDownEpisodeCascade
│       ├── extras.py        # BreakCoach, SessionTaskQueue, SpacedReview (1/3/7d), FocusMusic
│       ├── stats.py         # Transparent Focus Score & Hinglish summary
│       ├── store.py         # SQLite CRUD + privacy sanitizer + daily/weekly stats
│       └── simulator.py     # `--simulate-study` 2-hour scripted timeline harness
├── tests/
│   ├── test_study_prompt2.py
│   ├── test_study_prompt3_vision.py
│   └── test_whatsapp_and_risk.py
└── tools/
    ├── study_events_live_test.py
    └── phone_benchmark.py
```

---

## 3. Abhi Tak Kya-Kya Ho Chuka Hai (Completed & Verified)
1. **Voice & Wake-Word Pipeline:** Silero VAD + AEC3 + Deepgram/Groq STT + Edge-TTS + Sleep/Wake-up (`"so ja"` / `"Wake up Buggu"`) + Devanagari wake-word variants (`बगू`/`बुग्गू`).
2. **Clean 2D Transparent UI:** `assets/buggu_avatar.png` (`329x520`) integrated in `buggu/ui.py` with borderless drag, state under-glow, `Zzz` sleep indicator, and camera dot.
3. **Study Mode Core & Event Pipeline:**
   - State machine (`SETUP`, `FOCUS`, `SHORT_BREAK`, `LONG_BREAK`, `PAUSED`, `COMPLETED`, `ABORTED`), `away`/`distracted` intervals, 10s SQLite checkpointing & restore.
   - Deterministic Hinglish check-in, Win32 `SetWinEventHook` + SMTC events + Brave MV3 extension tab events + `yt-dlp` classifier + 5-tier `NudgePolicy`.
   - Vision cascade (`FaceLandmarker` + `efficientdet_lite0.tflite` + `YAWN_ALERT` + `DROWSY_ALERT` + `PHONE_ALERT` + `AWAY` + live OpenCV preview window).
4. **Notes & Study Plan:** `save_and_open_note` saves `.txt` to `Downloads` and opens it in `notepad.exe`.
5. **Verified Automated Checks (all passing in original workspace):**
   - `.\venv\Scripts\python.exe main.py --selftest` (8/8 layers PASS)
   - `.\venv\Scripts\python.exe main.py --simulate-study` (`SIMULATE_STUDY_ALL_OK`, 2-hr timeline `97.4%` score match)
   - `tests\test_study_prompt2.py` (`PROMPT2_TIMELINES_ALL_OK`)
   - `tests\test_study_prompt3_vision.py` (`PROMPT3_VISION_ALL_OK`)
   - `tests\test_whatsapp_and_risk.py` (`RISK_TIERS_COVERAGE_OK: 50/50 tools classified`, `PROMPT5_ALL_OK`)

---

## 4. Abhi Kya Refine & Working Karna Baaki Hai (OpenCode Action Plan)
OpenCode par is project ko **production-solid aur demo-ready** banane ke liye yeh priority items refine karne hain:

### Priority 1: Study Mode Phone Detection & Live Vision Tuning (`buggu/study/vision_cascade.py`, `buggu/vision_worker.py`)
- **Problem:** `efficientdet_lite0.tflite` haath mein pakde ya angled phone ko kai baar miss karta hai.
- **Refinement:**
  1. `tools\phone_benchmark.py` live run karke `docs\PHONE_BENCHMARK.md` ke numbers dekho.
  2. Agar recall kam hai toh `PluggableObjectDetector` ka default backend **YOLOX-nano ONNX** (Apache-2.0 via `onnxruntime`) par switch karo + optional `HandLandmarker` ROI crop add karo.
  3. Verify karo ki **Phone**, **Drowsy/Sleep**, **Yawn**, **Away**, aur **YouTube** alerts kabhi cross-trigger na hon aur OpenCV preview window cleanly toggle ho sake.

### Priority 2: YouTube `play_youtube` Speed & Ad-Buffering (`buggu/browser_ctrl.py`, `buggu/llm.py`)
- **Problem:** `play_youtube` SMTC `is_playing` ke liye `8.5s` tak wait karta hai; agar ad chal raha ho ya buffer ho toh LLM retry loop mein chala jaata hai.
- **Refinement:** Navigation / extension play start hote hi fast return karo; ad-skip background mein handle ho, aur `"open youtube and play <song>"` / `"youtube pe <song> chala do"` Hinglish variants fast-path mein cover hon.

### Priority 3: Deepgram WebSocket `[WinError 10053]` & STT Reliability (`buggu/stt.py`)
- **Problem:** Logs mein occasional `deepgram (nova-3) failed: [WinError 10053]` dikhta hai jo `groq-turbo` fallback trigger karta hai (extra latency + kabhi `"Thank you."` hallucinations).
- **Refinement:** Deepgram HTTP/WebSocket keep-alive / retry logic clean karo aur Hinglish Roman/Devanagari mixed utterances ke liye STT prompt/post-processing refine karo.

### Priority 4: WhatsApp, Google Meet & Spotify End-to-End Polish (`buggu/whatsapp_ctrl.py`, `buggu/browser_ctrl.py`, `buggu/spotify_api.py`)
- **Problem:** WhatsApp Desktop UIA vs Web fallback aur Meet auto-join (`Join now` click) ko real-world edge cases mein rock-solid banana hai; Spotify Free accounts par Web API playback fail hone par Desktop UIA / `spotify:` URI fallback chahiye.
- **Refinement:** Real desktop testing ke saath UIA element matching aur focus-guard reliability tighten karo.

### Priority 5: Study Mode Check-In & Strict Enforcement UX (`buggu/study/engine.py`, `buggu/study/checkin.py`)
- **Refinement:** Ensure `"Buggu, study mode"` bolne par hamesha task + timer duration cleanly poochhe aur confirm hone ke baad hi `FOCUS` start ho; strict mode mein YouTube/Instagram/Shorts bina extension connected hue bhi turant block/nudge hon.

---

## 5. Quick Verification Commands (OpenCode Terminal)
```powershell
cd C:\Users\adity\Desktop\buggu
$env:PYTHONPATH="."
.\venv\Scripts\python.exe main.py --selftest
.\venv\Scripts\python.exe main.py --simulate-study
.\venv\Scripts\python.exe tests\test_study_prompt2.py
.\venv\Scripts\python.exe tests\test_study_prompt3_vision.py
.\venv\Scripts\python.exe tests\test_whatsapp_and_risk.py
```
