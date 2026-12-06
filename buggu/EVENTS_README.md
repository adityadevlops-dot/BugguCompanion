# Buggu Event-Driven Voice Pipeline — Event & State Reference

## State Machine (`buggu/events.py` -> `State`)
- `IDLE`: Always-on mic & Silero VAD active. Requires wake word (`"Buggu"` / Porcupine).
- `LISTENING`: Speech detected; capturing full utterance until end-silence (`650 ms`). Timeout: `15 s`.
- `THINKING`: Transcribing via Groq Whisper + running fast-path or streaming Groq LLM + tools. Timeout: `20 s`.
- `SPEAKING`: Streaming `edge-tts` MP3 -> `miniaudio` PCM -> `sounddevice.OutputStream`. Barge-in enabled. Timeout: `30 s`.
- `FOLLOWUP`: `7.5 s` window after a reply where no wake word is required; extends each turn.
- `ALERT`: Proactive drowsiness/task alert speaking state. Timeout: `10 s`.

## Event Types (`buggu/events.py` -> `EventType`)
| Event | Emitted By | Purpose |
|---|---|---|
| `WAKE_DETECTED` | `DSPWorker` (Porcupine) | Cancels current turn, plays cached `"Haan bolo!"`, opens `FOLLOWUP`. |
| `SPEECH_START` | `DSPWorker` (Silero VAD) | Transitions `IDLE`/`FOLLOWUP` -> `LISTENING` for live orb feedback. |
| `UTTERANCE_READY` | `DSPWorker` | Delivers float32 `16 kHz` audio segment (`400 ms` pre-roll + speech) to `Orchestrator`. |
| `BARGE_IN` | `DSPWorker` | Sustained loud user speech during `SPEAKING` -> cancels turn & flushes `PCMAudioPlayer`. |
| `TURN_DONE` | `Orchestrator` (`finally`) | Guaranteed cleanup: reopens mic gate and transitions to `FOLLOWUP` or `IDLE`. |
| `STATE_TIMEOUT` | `Orchestrator` / `PipelineWatchdog` | Forces cancellation and resets state to `IDLE` if any stage hangs. |
| `PROACTIVE_SPEAK` | `VisionMonitor` / `ProactiveEngine` | Speaks reminder or drowsiness alert when `IDLE`/`FOLLOWUP`. |
| `SHUTDOWN` | `BugguWindow` | Gracefully cancels active tasks and stops `audio_in`, `dsp`, and `tts_out`. |
