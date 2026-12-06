# Buggu — current architecture (as of Phase 0)

Snapshot of what the code actually does today, written before changing behaviour.
Everything here was read from the source in this repo (not assumed). Line
references are to the files at the commit where Phase 0 started.

---

## 1. Process and thread map

One OS process runs the GUI. A second process (optional) runs vision. The
extension bridge is a localhost WebSocket server.

| Thread / process | Where | Owns | Lifetime |
|---|---|---|---|
| Qt main thread | `main.py`, `buggu/ui.py` | `QApplication`, avatar window, context menu | app |
| `BugguOrchestrator` | `orchestrator.py::_run_loop` | the single asyncio loop + event queue + state machine | app |
| `BugguDSP` | `dsp.py::DSPWorker._loop` | pulls 32 ms frames, runs Porcupine + Silero VAD, emits events | app |
| `BugguLoopback` | `loopback.py::LoopbackReference._loop` | WASAPI loopback (speaker reference) → soxr → 16 kHz buffer | app |
| `BugguWatchdog` | `watchdog.py::_loop` | 1 s health checks: audio stall, DSP stall, stuck state, ducking | app |
| `BugguLLMKeepAlive` | `llm_router.py::start_keepalive_ping` | HTTP/2 keep-alive every 30 s | app |
| `BugguMetrics` | `metrics.py::start_exporter` | 60 s snapshot → log line + JSON file | app |
| `BugguWinRT` | `smtc.py::_ensure_dispatcher` | **the only** thread allowed to touch WinRT/SMTC objects | app |
| `BugguHotkey` | `wake/hotkey.py::_run` | Win32 `RegisterHotKey` message pump (fallback only) | app |
| `BugguExtBridge` | `ext_bridge.py::_run_server` | asyncio loop for the localhost WebSocket | app |
| `BugguVisionClient` | `vision.py::_accept_loop` | TCP socket to the vision worker | app |
| `BugguWinEvent(Worker|Watchdog)` | `study/win_events.py` | foreground/hook events + debounce worker | app |
| SMTC event monitor | `study/smtc_events.py` | media/playback change events | app |
| `ProactiveEngine` | `proactive.py::_loop` | 5–30 s tick: study timer, task nudges, distractions | app |
| `vision_worker` **process** | `buggu/vision_worker.py` | MediaPipe Face/Object/Hand + OpenCV preview | while camera on |
| `buggu.spotify_api` / `whatsapp_ctrl` | on demand | blocking calls run in worker threads | per call |

> Known issue found in Phase 0: SMTC used to be called from arbitrary threads
> (`asyncio.run` in a throwaway pool). WinRT objects are apartment-bound, so that
> produced a **native** `0x8001010E` (RPC_E_WRONG_THREAD) that aborts the
> interpreter instead of raising. Every SMTC call is now marshalled onto
> `BugguWinRT`. See `smtc.py::_run_sync`.

---

## 2. Data flow: microphone → cloud

```
 sounddevice WASAPI InputStream (16 kHz mono, 512-sample blocks)
   └─ audio_in.AudioInputStream  ── ring buffer (deque, 300 frames)
        └─ DSPWorker._loop  (thread)
             └─ Segmenter.process(frame)
                  1. wake_gate.process(frame)        # local, Porcupine, no network
                  2. mic/speaking gate               # SPEAKING / MIC_GATED
                  3. IDLE/SLEEPING privacy gate      # IDLE_NO_WAKE / SLEEPING_NO_WAKE
                  4. Silero VAD                      # prob + RMS
                  5. accumulate utterance (+1.5 s pre-roll) → UTTERANCE_READY
        └─ Orchestrator.post_event(UTTERANCE_READY)
             └─ Orchestrator._run_utterance_turn()   (asyncio)
                  a. LoopbackReference.get_recent()  # speaker reference
                  b. OptionalAEC3.process()          # echo cancellation
                  c. coherence gate (bleed?)         # COHERENCE_BLEED
                  d. speech-quality gate (Silero)    # non-speech -> no score
                  e. speaker verify (flag)           # SPEAKER_REJECTED
                  f. cloud budget guard (flag)       # CLOUD_BUDGET
                  f. transcribe_segment_with_meta()  ← THE ONLY UPLOAD POINT
                       ├─ metrics.record_cloud_audio(cause, seconds)
                       ├─ STTRouter.transcribe()
                       │    ├─ Deepgram (HTTP/2 REST, /v1/listen)
                       │    ├─ Groq whisper-large-v3-turbo (OpenAI-compatible HTTP)
                       │    └─ Groq whisper-large-v3
                       └─ hallucination/empty/low-conf filters → DropReason
```

**Every place microphone audio can leave the machine (after Phase 1):**

| # | Path | Cause tag | Notes |
|---|---|---|---|
| 1 | `Orchestrator._run_utterance_turn` after a local wake (hotkey / click / keyword) | `wake_triggered` | intended |
| 2 | same, when `require_wake=False` (FOLLOWUP / LISTENING after a wake) | `followup` | intended |
| 3 | ~~`require_wake=True` while IDLE~~ | ~~`idle_vad`~~ | **blocked before the network call** |
| 4 | ~~`Orchestrator._run_sleep_wake_check` (SLEEPING)~~ | ~~`sleep_vad`~~ | **deleted**; SLEEPING audio is dropped locally |
| 5 | `selftest.py` row 6 and `tests/test_aec_protocol.py` | `other` | test-only |

There is no other call site: `stt.transcribe_segment*` is imported in exactly
those files. `DeepgramStreamSession` (WebSocket) exists but is **not wired in**.
Rows 3 and 4 are enforced by a single `cloud_upload_allowed()` check placed
immediately before the only cloud-egress call (Phase 1).

**What decides an upload today** (`dsp.Segmenter.process` + `orchestrator`):

* The segmenter will not even *emit* an IDLE/SLEEPING utterance unless a local
  wake armed it (`dsp.py`, defence in depth).
* Independently, the orchestrator checks `cloud_upload_allowed(state, from_wake)`
  immediately before the single cloud-egress call. A turn that is not licensed
  is counted as `idle_no_wake` / `sleeping_no_wake` and returns without a network
  call. This is the authoritative gate (Phase 1).
* There is no post-STT wake check any more: unlicensed turns never reach STT, so
  `idle_vad` is structurally unreachable.
* An armed window is still a *local* licence, but it can only produce an upload
  when it was opened by a local wake event — which is exactly the intended rule.

---

## 3. Feature flags (read from `config.py` / env)

| Flag | Default | Effect |
|---|---|---|
| `BUGGU_ENABLE_WAKE_GATE` | true | instantiate Porcupine gate |
| `BUGGU_WAKE_SENS_AWAKE` / `_SLEEPING` | 0.55 / 0.60 | Porcupine sensitivity per mode |
| `BUGGU_WAKE_PRE_ROLL_MS` | 1500 | local pre-roll kept before a wake |
| `BUGGU_WAKE_ARM_WINDOW_SEC` | 8.0 | capture window after wake/hotkey |
| `BUGGU_ENABLE_HOTKEY_WAKE` / `BUGGU_HOTKEY_ALWAYS` | true / false | hotkey fallback |
| `BUGGU_ENABLE_CLOUD_BUDGET_GUARD` | true | block followup uploads past budget |
| `BUGGU_CLOUD_AUDIO_BUDGET_SEC_PER_HOUR` | 600 | budget threshold |
| `BUGGU_FOLLOWUP_ACTIVE_SEC` | 8.0 | followup window |
| `BUGGU_VISION_OBJECT_BACKEND` | mediapipe | study vision backend |
| `BUGGU_STUDY_STRICT_ENFORCE` | false | study strict actions |
| `BUGGU_FOCUS_MUSIC` | **false** (new in Phase 0) | focus music side effect |
| `ENABLE_COHERENCE_GATE` | true (constant) | loopback bleed gate |
| `ENABLE_AEC3` | `BUGGU_ENABLE_AEC3`, default true | LiveKit AEC3 |
| `ENABLE_SPEAKER_VERIFY` | `BUGGU_ENABLE_SPEAKER_VERIFY`, default false | speaker verification |
| `SPEAKER_VERIFY_THRESHOLD` | `BUGGU_SPEAKER_THRESHOLD`, default 0.62 | cosine accept threshold |
| `SPEAKER_MIN_SPEECH_RATIO` | `BUGGU_SPEAKER_MIN_SPEECH_RATIO`, default 0.08 | min Silero speech frames before an embedding is trusted |
| `ENABLE_VAD_BARGE_IN` | false | barge-in by VAD |

Phase 1 flags (`cloud_upload_allowed`, hotkey wake) and Phase 2 speaker
verification are implemented and exercised; Phase 3 flags are not yet.

---

## 4. State machine

`State`: `IDLE`, `SLEEPING`, `DEGRADED` (UI only), `LISTENING`, `THINKING`,
`SPEAKING`, `FOLLOWUP`, `ALERT`.

```
IDLE ──wake/hotkey──> SPEAKING(wake ack) ──TURN_DONE──> FOLLOWUP ──timeout──> IDLE
IDLE ──speech_start──> LISTENING ──utterance──> THINKING ──> SPEAKING ──> FOLLOWUP/IDLE
SPEAKING ──barge_in──> LISTENING
any ──"so ja"──> SLEEPING ──UTTERANCE_READY──> transcribe(!) ──"wake up buggu"──> SPEAKING
```

Each non-IDLE state arms `_state_timer`; `PipelineWatchdog` forces a
`STATE_TIMEOUT` if a state is stuck > 35 s. The DSP gate is pushed on every
transition (`set_gate(open_gate, speaking_mode, in_idle, ...)`).

---

## 5. Outbound network destinations

| Destination | Module | Carries |
|---|---|---|
| `api.deepgram.com` (`/v1/listen`, `/v1/projects`) | `stt.py` | **audio** (WAV) |
| `api.groq.com` (chat + `/audio/transcriptions`) | `stt.py`, `llm_router.py` | audio (fallback STT), text |
| `generativelanguage.googleapis.com` | `llm_router.py`, `vision.py` | text, screenshots |
| `api.cerebras.ai` | `llm_router.py` | text |
| `api.deepgram.com/v1/speak` | `tts_out.py` | text (TTS) |
| `speech.platform.bing.com` (edge-tts) | `tts_out.py` | text (TTS) |
| `accounts.spotify.com`, `api.spotify.com` | `spotify_api.py` | search/metadata |
| `www.googleapis.com/youtube/v3` | `browser_ctrl.py` | search queries |
| `www.youtube.com` (yt-dlp metadata) | `study/youtube_meta.py` | video ids |
| `127.0.0.1:8765` (extension), `127.0.0.1:9222` (CDP), loopback TCP | local | — |

Audio leaves **only** through `stt.py`. Login/PKCE callbacks stay on localhost.

---

## 6. Persistence and privacy

| Store | Path | Encryption |
|---|---|---|
| facts / messages / contacts / study | `data/buggu_memory.db` | Fernet key, DPAPI-protected key file |
| voiceprint (WeSpeaker 256-d embedding) | `data/user_voiceprint.json` | **Fernet**, DPAPI-protected key |
| API keys | Windows Credential Manager (`BugguAI`) | DPAPI (OS) |
| metrics snapshot | `logs/metrics_latest.json` | none, counts only, no text |
| debug log | `logs/buggu_debug.log` | `redact_pii` on every `log_turn` |

No raw audio is written to disk anywhere (`pcm_to_wav` keeps bytes in memory).
Verified by grep in Phase 7; Phase 0 did not change this.

---

## 7. Gaps Phase 0 deliberately leaves alone

1. ~~IDLE/SLEEPING can still upload when the segmenter is "armed"~~ — **closed in
   Phase 1**: `cloud_upload_allowed()` is enforced on the live path immediately
   before the only cloud-egress call (see `PHASE_1_REPORT.md`).
2. ~~`_run_sleep_wake_check` transcribes SLEEPING audio~~ — **closed in Phase 1**:
   the method was deleted; SLEEPING audio is dropped locally as
   `sleeping_no_wake`, and a hotkey wakes the assistant without any upload.
3. ~~No speaker verification in practice (flag off, 32-band spectral profile, not a
   real embedding).~~ → **closed in Phase 2**: real WeSpeaker ResNet34 embedding,
   encrypted print, Silero speech-quality guard, owner accepted 0.99 and stranger
   rejected 0.20 on the live gate path. Verification stays opt-in
   (`BUGGU_ENABLE_SPEAKER_VERIFY`). See `PHASE_2_REPORT.md`.
4. `_select_relevant_tools` is keyword pruning; router recall is unmeasured. →
   **Phase 3**
5. `play_youtube` blocks: after navigation it polls SMTC for playback up to
   ~7 s (`browser_ctrl.py`, 4.0 s + 3.0 s waits) before returning. → **Phase 3**
6. Vision phone detection relies on EfficientDet-Lite0 only. → **Phase 5**

Note: `PLAY_YOUTUBE 8.5s` in the old handoff log is consistent with a 4 s + 3 s
poll chain plus CDP/PWA navigation, not a single 8.5 s sleep.
