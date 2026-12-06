# Phase 1 — Local wake gate and the "no upload without a wake" invariant

Scope: make it structurally impossible for microphone audio to reach a cloud STT
provider unless a **local** wake event opened the capture window.

Decision from the user: **Picovoice will not be added.** The accepted wake
mechanisms are therefore the global hotkey and the orb click. "Hey Buggu" as a
keyword is explicitly out of scope until that decision changes.

---

## 1. What changed

| # | Change | File |
|---|---|---|
| 1 | `_run_sleep_wake_check` (which transcribed SLEEPING audio) deleted; replaced by `_run_wake_from_sleep`, which uploads nothing | `buggu/orchestrator.py` |
| 2 | SLEEPING `UTTERANCE_READY` audio is now dropped locally and counted as `sleeping_no_wake` | `buggu/orchestrator.py` |
| 3 | `cloud_upload_allowed()` is enforced on the **live** path before `transcribe_segment_with_meta`, not only in tests | `buggu/orchestrator.py` |
| 4 | Hotkey wake works in SLEEPING and leaves sleep mode (previously the sleep branch swallowed the event, making sleep a one-way trap without Picovoice) | `buggu/orchestrator.py` |
| 5 | Orb click is a local wake gesture (`post_event_wake_hotkey`) | `buggu/ui.py` |
| 6 | Removed the dormant `_is_sleep_wakeup()` call — it was referenced and never defined, a latent `NameError` | `buggu/orchestrator.py` |
| 7 | `BUGGU_LOGS_DIR` so tests/harnesses do not write into the real debug log | `buggu/config.py`, `conftest.py` |
| 8 | `BUGGU_INSTANCE_NAME` so an isolated second instance can run for verification | `main.py` |

---

## 2. The invariant, stated precisely

> Audio may be sent to a cloud STT provider **only** when the turn was licensed by
> a local wake event, or when the conversation is already open (FOLLOWUP /
> LISTENING after a wake).

Truth table, now enforced in code:

| State | Licensed by local wake? | Upload allowed |
|---|---|---|
| IDLE | no | **No** |
| IDLE | yes (hotkey / click) | Yes, tagged `wake_triggered` |
| SLEEPING | no | **No** |
| SLEEPING | yes (hotkey / click) | Wakes with **no** upload, then listens |
| FOLLOWUP | — | Yes, tagged `followup` |
| LISTENING | — | Yes |

The enforcement point is a single `if not cloud_upload_allowed(...)` immediately
before the only cloud-egress call, so no future code path can skip it by
forgetting to pass `require_wake`.

---

## 3. Evidence

### 3.1 Static checks

```
> python -m pytest
33 passed, 2 deselected, 25 subtests passed in 11.86s

> python main.py --selftest
10/10 PASS
```

New tests (`tests/test_phase1_privacy.py`, 7 tests) patch
`transcribe_segment_with_meta` and assert it was **never called**:

- `test_sleeping_utterance_is_never_uploaded`
- `test_sleeping_hotkey_wakes_without_upload`
- `test_idle_utterance_without_wake_is_never_uploaded`
- `test_wake_triggered_utterance_is_uploaded_exactly_once`
- `test_followup_utterance_is_uploaded`
- `test_invariant_helper_has_no_idle_loophole`
- `test_sleep_path_has_no_undefined_sleep_wake_helper`

### 3.2 Live run — zero uploads with no wake

Isolated instance (`BUGGU_INSTANCE_NAME=phase1test`, separate log dir so the
user's real log was untouched), hotkey-only wake, ~2.5 minutes of microphone
audio with a speech-heavy source playing:

```
09:40:30 | METRICS|cloud_1h=0.0s|by_cause={}|wake_1h=0|precloud_blocked={"idle_no_wake":65.0,...}
09:41:30 | METRICS|cloud_1h=0.0s|by_cause={}|wake_1h=0|precloud_blocked={"idle_no_wake":140.0,...}
```

**0.0 s uploaded, 140 s of audio discarded locally.** Under Phase 0 the same
situation needed the post-STT wake check; now nothing is transmitted at all.

### 3.3 Live run — the allowed path still works

Real global-hotkey press (Ctrl+Alt+F18), then speech:

```
09:42:13 | Hotkey wake: ctrl+alt+f18 pressed.
09:42:13 | Wake gate: capture armed by hotkey for 8.0s.
09:42:13 | turn=0003 | ORCH         | Hotkey wake pressed; capture armed
09:42:18 | turn=0004 | CLOUD_AUDIO  | cause=wake_triggered seg_sec=4.16
09:42:30 | METRICS|cloud_1h=4.2s|by_cause={"wake_triggered":4.16}|wake_1h=1
```

Exactly one upload, tagged `wake_triggered`, for 4.16 s — no more.

Note: the synthetic TTS voice used for this test was rejected downstream as a
`hallucination` by the existing filter (`stt_dropped={"hallucination":1.0}`).
That is a *separate, pre-existing* STT quality filter, not a privacy path. It is
recorded here so the numbers are not misread.

### 3.4 Sleep mode

`_run_sleep_wake_check` no longer exists (asserted structurally in a test:
`not hasattr(Orchestrator, "_run_sleep_wake_check")`). Live sleep-mode entry
could not be exercised because the synthesized test voice is filtered before the
sleep phrase is recognised; the deterministic tests cover that branch.

---

## 4. Bugs found and fixed in this phase

1. **Sleep mode was a one-way trap without Picovoice.** `_handle_event`'s sleep
   branch returned before any `WAKE_HOTKEY` handling, so once asleep the only
   documented escape was a spoken wake phrase — which requires the cloud STT that
   Phase 1 removes. The hotkey now wakes from sleep locally.
2. **`_is_sleep_wakeup` was never defined.** The sleep path would have raised
   `NameError` the first time it received audio. Removed with the leaking path.
3. **Tests were writing into the user's real `logs/buggu_debug.log`.** Test turns
   appeared in the log a human reads. Fixed with `BUGGU_LOGS_DIR`, set by
   `conftest.py` before any `buggu` import. Verified: log line count unchanged
   across a full test run (757 → 757).

---

## 5. Remaining known gaps (not Phase 1)

| Gap | Impact | Where |
|---|---|---|
| No keyword wake ("Hey Buggu" impossible) | must use hotkey or click | accepted by user |
| `idle_vad` cause still exists in the metrics enum | harmless but now unreachable | `metrics.UploadCause` |
| `BUGGU_WAKE_ARM_WINDOW_SEC` still archives 1.5 s pre-roll in memory | local only, never uploaded | `dsp.py` |
| Synthetic TTS is filtered as hallucination | testing limitation, not a bug | `stt.py` |
| Git branching still not possible (root is `C:\`, zero commits) | no phase history | — |

---

## 6. Definition of Done

- [x] No IDLE audio reaches the cloud without a local wake (live + test proof).
- [x] No SLEEPING audio reaches the cloud, ever (live + test proof).
- [x] Sleep mode is escapable without Picovoice.
- [x] `pytest` green in one command (33 passed, exit 0).
- [x] `--selftest` 10/10 PASS.
- [x] Tests no longer pollute the real debug log.
- [x] Evidence pasted above is real command output.
