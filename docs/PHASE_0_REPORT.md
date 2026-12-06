# Phase 0 report — baseline, metrics and test harness

Status: **code + auto checks complete, waiting on one HUMAN run (`tools/baseline_run.py`).**
Scope: Phase 0 only. No Phase 1 behaviour was changed; the two leaks listed
below are now *measured*, not fixed.

---

## 1. What changed (files and functions)

### New

| File | Purpose |
|---|---|
| `buggu/metrics.py` | `Metrics` registry, `UploadCause` / `MetricSeries`, rolling 1 h window, 60 s exporter (`METRICS\|…` log line + `logs/metrics_latest.json`), `format_table()`, tens of module-level `record_*` helpers. |
| `tests/test_metrics.py` | cause split, window expiry, reason enumeration, provider-error keying, snapshot round-trip, table completeness. |
| `tests/test_metrics_export.py` | the exporter thread really writes the JSON + is idempotent. |
| `tests/test_wake_gate.py` | privacy contract of the segmenter (blocked in IDLE/SLEEPING, exactly one capture per wake/hotkey, pre-roll present, `cloud_upload_allowed` truth table). |
| `pytest.ini` | `-m "not live and not cloud"`, `--strict-markers`, 600 s timeout, markers. |
| `conftest.py` | repo root on `sys.path` so `import buggu` works without `PYTHONPATH`. |
| `tools/baseline_run.py` | HUMAN driver: launches the app, polls the snapshot, writes `docs/BASELINE.md`. |
| `docs/ARCHITECTURE_CURRENT.md` | threads, queues, flags, audio flow, every cloud egress, persistence. |

### Modified

| File | Change |
|---|---|
| `buggu/drop_reasons.py` | added `WAKE_REQUIRED_BUT_MISSING`, `NEAR_SILENT`, `LOW_CONFIDENCE`, `UNSUPPORTED_LANGUAGE`, `PROVIDER_ERROR`, `NO_PROVIDER` (codes are append-only). |
| `buggu/dsp.py` | `Segmenter._note_block()`/`_flush_blocked()` turn every local drop into counted audio-seconds; wake events counted by source; `_start_capture` flushes pending blocks. |
| `buggu/stt.py` | `STTRouter.transcribe()` now returns `(text, provider, DropReason)`; provider failures call `record_stt_provider_error(provider, exc)` with class + errno/winerror. New `is_hallucination()`, `transcribe_segment_with_meta(audio, turn_id, cause)` — **the single upload point**, records `cloud_audio_seconds:<cause>`. `transcribe_segment()` kept as a thin wrapper. |
| `buggu/orchestrator.py` | per-turn uploads now tagged with `UploadCause`; coherence/speaker/budget/wake-miss gates log + count `DropReason`s; budget guard reads the shared metrics window (removed `cloud_sec_idle/_wake`); `_run_sleep_wake_check` records `sleep_vad` audio and `wake_rejected_by`; metrics exporter started/stopped with the app. |
| `buggu/llm.py` | `_looks_like_action_request()` + `_selected_group_names()`; an action-shaped utterance answered with prose records `tool_miss` and logs `TOOL_MISS`. |
| `buggu/smtc.py` | **bug fix:** all WinRT/SMTC calls now marshal onto one apartment-initialised `BugguWinRT` thread. Before this, calling SMTC off-thread aborted the interpreter with native `0x8001010E` (see §4). Public wrappers tolerate a failed dispatcher. |
| `buggu/config.py` | `ENABLE_FOCUS_MUSIC` (default **false**) so study sessions cannot start real playback during tests/dry runs. |
| `buggu/study/extras.py` | focus music respects the flag. |
| `buggu/selftest.py` | new rows **9. Metrics** and **10. Pytest**; honest wake-gate wording (no more "FALLBACK(regex)"); cleaner pytest summary; the metrics row writes to `logs/metrics_selftest.json` so it never clobbers live counters. |
| `main.py` | `--metrics` prints the last persisted snapshot + in-process counters; startup notice no longer claims a cloud wake path. |
| `buggu/ui.py` | orb tooltip matches the real degraded behaviour. |
| `tests/test_study_prompt2.py`, `test_study_prompt3_vision.py` | wrapped `run_all()` in a pytest test (hermetic suites), `main()` kept. |
| `tests/test_memory_and_security.py`, `test_whatsapp_and_risk.py` | marked `live` (keyring + real DB + CDP writes) and wrapped for collection. |
| `tests/test_aec_protocol.py` | marked `live` + `cloud` (mic + paid STT). |

### Dependencies added to the venv (not pinned in `requirements.txt` yet)

`pytest 9.2.0`, `pytest-timeout 2.4.0`. These are dev-only; say the word and I'll
add a `requirements-dev.txt` instead of touching runtime pins.

---

## 2. Test evidence (AUTO — run in this workspace)

### `pytest` (the one command the plan asks for)

```
> .\venv\Scripts\python.exe -m pytest
....................                            [100%]
20 passed, 2 deselected, 25 subtests passed in 12.32s
exit=0
```

The 2 deselected are the `live` suites (`memory_and_security`, `whatsapp_and_risk`)
because they write to the real encrypted DB / keyring / CDP. They still pass when
run explicitly:

```
> .\venv\Scripts\python.exe tests\test_memory_and_security.py
KEYRING_MIGRATED: ['GROQ_API_KEY', 'DEEPGRAM_API_KEY', 'GEMINI_API_KEY']
...
PROMPT6_ALL_OK

> .\venv\Scripts\python.exe tests\test_whatsapp_and_risk.py
RISK_TIERS_COVERAGE_OK: 50/50 tools classified
...
PROMPT5_ALL_OK
```

Pre-existing suites unchanged: `PROMPT2_TIMELINES_ALL_OK`, `PROMPT3_VISION_ALL_OK`
(now also collected by pytest).

### `--selftest` (10 rows, all PASS)

```
=== BUGGU SELF-TEST RESULTS ===
Layer              | Status | Detail
1. Environment     | PASS   | Python 3.13.12, all 11 pkgs OK
2. Config / Keys   | PASS   | GROQ+Silero OK; Warn: PICOVOICE_ACCESS_KEY missing, hey_buggu_windows.ppn missing (hotkey-only wake, cloud wake disabled)
3. Mic Input       | PASS   | [1] Microphone Array (Realtek(R) Au, 30 fps
4. Silero VAD      | PASS   | max_prob=1.000
5. Wake Word       | PASS   | Porcupine=OFFLINE(hotkey fallback, no cloud wake), wake-word strip regex=True
6. STT (Groq)      | PASS   | 2.30s -> 'Hi Buggu, what is the time?'
7. LLM + Tools     | PASS   | 2.26s -> 'CPU 37.4 %, RAM 86.2 %, Battery 80 % (charging)…'
8. TTS Playback    | PASS   | played 2.21s via sounddevice
9. Metrics         | PASS   | causes=['idle_vad', 'wake_triggered'] window=3600s snapshot_written=True
10. Pytest         | PASS   | 20 passed, 2 deselected, 25 subtests passed
exit=0
```

Rows 6–8 use the mic, Groq and the speakers, so this row set is also a live
smoke test. (Row 7 redacted to keep the line short.)

### `--metrics`

```
> .\venv\Scripts\python.exe main.py --metrics
No persisted snapshot yet; showing in-process counters.
cloud_audio_seconds(1h)  total=0.0s
  - wake_triggered 0.0s / followup 0.0s / idle_vad 0.0s / sleep_vad 0.0s / other 0.0s
wake_events(1h) 0 | wake_rejected_by(1h) 0 | precloud_blocked_by(1h) 0
stt_dropped_by(1h) 0 | stt_provider_errors(1h) 0 | tool_miss(1h) 0
```

### Real app, headless 80 s run (metrics pipeline end-to-end)

Launched `main.py`, let it run with the room quiet, then read the file it wrote:

```
logs/metrics_latest.json:
{"generated_at": "2026-12-05T03:24:30+00:00", "uptime_sec": 67.9,
 "cloud_audio_seconds_1h": {}, "cloud_audio_seconds_total": {},
 "wake_events_1h": 0, "wake_events_by_source_1h": {},
 "precloud_blocked_by_1h": {"idle_no_wake": 53.0, "speaking": 21.0},
 "precloud_blocked_seconds_1h": {"idle_no_wake": 42.4, "speaking": 16.8},
 "stt_dropped_by_1h": {}, "stt_provider_errors_1h": {}, "tool_miss_1h": 0}

logs/buggu_debug.log:
08:54:30 | INFO | METRICS|cloud_1h=0.0s|by_cause={}|wake_1h=0|...
                 |precloud_blocked={"idle_no_wake":53.0,"speaking":21.0}|...
```

This is the whole Phase 0 loop working on the real pipeline: 42.4 s of room
audio was **discarded locally** in IDLE and **0 s went to any provider**.

### `tools/baseline_run.py` report builder (dry-checked with synthetic samples)

Rendered `docs/BASELINE.md` layout correctly, including the per-cause table,
local-blocked seconds, provider errors and the s/hour projection. It also
surfaced a real encoding bug (`≈`/Devanagari crash a cp1252 console) which is now
fixed by forcing UTF-8 on the tool's stdout/stderr.

---

## 3. HUMAN steps you must run and what to paste back

### H-P0.1 — 20-minute baseline with media playing (needed to close Phase 0)

```powershell
cd C:\Users\adity\OneDrive\Desktop\buggu
.\venv\Scripts\python.exe tools\baseline_run.py --minutes 20 --commands-tried 5 --commands-ok 4
```

Before pressing Enter: start your speech-heavy YouTube video on the speakers at
normal volume. During the run say "Hey Buggu" a few times and give 3–5 real
commands; change `--commands-ok` to the number that actually worked before you
launch, or edit the generated `docs/BASELINE.md` afterwards.

Then paste back:
1. the final console line (`RESULT: … s of cloud audio … s/hour`), and
2. `docs/BASELINE.md`.

If it is noisy or the app misbehaves, also paste the last 40 lines of
`logs/buggu_debug.log`.

That table plus this report closes Phase 0's Definition of Done ("every
audio-to-cloud path is counted by cause, and the baseline table exists"). The
table does not exist yet because it needs your speakers and your video — I can't
hear your room.

---

## 4. Measured numbers vs targets

| Metric | Target | Now | Evidence |
|---|---|---|---|
| Cloud audio paths attributed to a cause | all | 5/5 (`wake_triggered`, `followup`, `idle_vad`, `sleep_vad`, `other`) | `stt.transcribe_segment_with_meta` is the only upload point |
| Audio-seconds while IDLE/SLEEPING without a wake | 0 s | **>0** (42.4 s local in 68 s of quiet room; `idle_vad` still reachable) | snapshot above; `test_wake_gate.py` pins the current contract |
| `pytest -q` green | yes | 20 passed + 25 subtests, exit 0 | §2 |
| Metrics visible + persisted every 60 s | yes | yes, JSON + log line | §2 real run |
| SMTC interpreter abort | none | fixed (was reproducible) | §5 |

---

## 5. Known issues, bugs found, and STUCK items

1. **Fixed — SMTC crashed the interpreter.** `RPC_E_WRONG_THREAD` (`0x8001010E`)
   at `smtc._run_sync` when SMTC was called from a short-lived
   `ThreadPoolExecutor`/loop (hit by `study.engine → extras → spotify_api`,
   and therefore by any `pytest` run). WinRT is apartment-bound; all calls now
   run on one MTA thread with a 6 s ceiling, and failures return a safe default.
2. **Fixed — focus music had a real side effect inside tests.** Starting a study
   session launched Spotify. Now gated behind `ENABLE_FOCUS_MUSIC` (default off).
3. **Fixed — rolling window was destructive.** A 1 h read used to delete older
   samples so a 3 h read returned nothing; retention is now 24 h and reads are
   non-destructive (`test_rolling_window_expires_old_audio`).
4. **Fixed — snapshot path was captured at definition time**, so tests/tools
   could not redirect it. Now resolved per call.
5. **Open (Phase 1) — IDLE can still be uploaded via an "armed" window.** The
   segmenter treats wake/hotkey arming as permission; the orchestrator checks for
   the wake word *after* STT on that path. This is why `idle_vad` is non-zero in
   the baseline. Deliberately not changed in Phase 0; the test already encodes
   the required post-Phase-1 truth table.
6. **Open (Phase 1) — SLEEPING audio is transcribed** by
   `_run_sleep_wake_check`. Now counted as `sleep_vad` so the baseline shows it.
7. **Warning — Porcupine is unavailable in this workspace** (no
   `PICOVOICE_ACCESS_KEY`, no `hey_buggu_windows.ppn`), so the app is in
   hotkey-only degraded wake. Any wake-word number in the baseline will reflect
   that, not Phase 1's target. This is your prerequisite **H1**.
8. **Not attempted — git branching.** The workspace git root is `C:\` with zero
   commits, so `opencode/phase-N` branches and "small commits" can't be done
   safely from here. Nothing was committed or reverted. If you want history, run
   `git init` inside `buggu\` and I'll start branching from Phase 1.
9. **Not attempted — `requirements.txt` dev pins.** Two dev packages are in the
   venv only; ask and I'll split runtime vs dev requirements.
10. **Fixed — the hotkey fallback never fired, for three stacked reasons.**
    This is the cause of "buggu not listening" during the baseline run.
    - `buggu/wake/hotkey.py` used `ctypes.wintypes.MSG` without importing
      `ctypes.wintypes`. On Python 3.13 that submodule is no longer imported
      implicitly, so the pump thread registered the hotkey and then died on
      `AttributeError`. Evidence: `python -c "import ctypes; hasattr(ctypes,'wintypes')"`
      → `False`.
    - `Orchestrator._handle_event` had no `EventType.WAKE_HOTKEY` branch, so even
      a delivered hotkey was dropped. The event was posted and never consumed.
    - `config.WAKE_HOTKEY` read only `BUGGU_WAKE_HOTKEY`, but `.env` defines
      `WAKE_HOTKEY`, so the configured value was ignored.
    Covered by `tests/test_hotkey_wake.py`, which registers a real global hotkey,
    posts `WM_HOTKEY` to the pump thread, and asserts the callback runs.
11. **Fixed — silent pump death is now loud.** The message pump wraps
    `GetMessageW` and records `pump_error:<type>` instead of vanishing.

### Evidence for §5.10 (real output, 2026-12-05)

Before the fix, Python 3.13 has no implicit `ctypes.wintypes`:

```
> python -c "import ctypes; print(hasattr(ctypes,'wintypes'))"
False
```

After the fix, a live app run with `BUGGU_WAKE_HOTKEY=ctrl+alt+f18`, plus a
programmatic Ctrl+Alt+F18 keypress, produced this turn:

```
09:23:58 | INFO | Hotkey wake: registered ctrl+alt+f18 (id=45056).
09:23:59 | INFO | Hotkey wake active: ctrl+alt+f18
09:24:33 | INFO | turn=0002 | ORCH         | Hotkey wake pressed; capture armed
09:24:33 | INFO | turn=0002 | STATE        | IDLE -> SPEAKING (wake_ack)
09:24:35 | INFO | turn=0002 | STATE        | SPEAKING -> FOLLOWUP (turn_2_done)
09:24:36 | INFO | turn=0002 | STATE        | FOLLOWUP -> LISTENING (speech_start)
09:24:39 | INFO | turn=0003 | CLOUD_AUDIO  | cause=wake_triggered seg_sec=2.53
09:24:42 | INFO | turn=0003 | STT          | Transcript (groq-turbo): 'India has the best food to ever.'
09:24:44 | INFO | turn=0003 | STATE        | THINKING -> SPEAKING (tts_stream)
```

That is the whole ladder: hotkey → local arm → wake ack → FOLLOWUP → VAD capture
→ exactly one cloud upload tagged `wake_triggered` → STT → LLM → TTS. The
transcript is the YouTube video playing on the speakers, which is expected in a
degraded (keyword-less) run.

`pytest` after the change: **26 passed, 2 deselected, 25 subtests, exit 0.**
`--selftest`: **10/10 PASS.**

---

## 6. Flags added and their defaults

| Flag | Default | Where | Effect |
|---|---|---|---|
| `BUGGU_FOCUS_MUSIC` | `false` | `config.ENABLE_FOCUS_MUSIC` | allow study focus music to actually start playback |
| `BUGGU_ENABLE_CLOUD_BUDGET_GUARD` | `true` | existing | still honoured; now reads shared metrics |
| `BUGGU_CLOUD_AUDIO_BUDGET_SEC_PER_HOUR` | `600` | existing | budget threshold |
| `BUGGU_TEST_MODE` | unset | `conftest.py` sets `1` | marker for hermetic runs (no behaviour change yet) |

No metric or privacy default was loosened in this phase.

---

## 7. Definition of Done checklist

- [x] Every audio-to-cloud path is counted by cause — the only upload function is
      `stt.transcribe_segment_with_meta`, and all 5 causes are in the table.
- [x] `pytest -q` passes with one command (exit 0).
- [x] `--selftest` prints the new metrics + pytest rows.
- [x] Architecture of the current system documented.
- [ ] Baseline table with media playing — **needs H-P0.1 (your speakers, your video).**

Stopping here per the plan's kickoff rule. After you paste the baseline table I
can start **Phase 1 (local wake gate)**.
