# Phase 9 — YouTube reuse, honest success, and WhatsApp launch verification

Source of scope: the two bugs the user reported ("baar baar naya tab khol raha hai",
"sahi gaana nahi chala raha"), plus the two app-control gaps found while fixing them.
Phase 9 adds no new features; it makes success claims match what is actually on
screen.

Every number below came from a command run on this machine.

---

## 1. Summary

| # | What Phase 9 fixed | Where |
|---|---|---|
| 1 | A second/third song spawned a new window (7.5 s budget expired before YouTube's ~11 s autoplay) | `browser_ctrl._youtube_search_in_window` |
| 2 | Typing a query let YouTube accept its autocomplete suggestion ("kesariya" → "kesariya slowed reverb") | `_youtube_submit_search` |
| 3 | The search box kept the previous query, producing "kesariyadespacito" | `_youtube_search_box_text` + clear-then-paste |
| 4 | OCR reads a trailing "a" as "d" ("kesariyd"), so exact verification rejected a correct search | `_youtube_texts_match` (ratio ≥ 82, OCR-read text only) |
| 5 | The header search-field line scored a perfect result match and was clicked | `_youtube_results_floor` (chips-anchored y floor) |
| 6 | A click that did not navigate was still reported as success (Tum Hi Ho reply while Despacito played) | click → navigate loop + 2 attempts |
| 7 | Pressing `k` was measured to **pause** an already-playing video | removed entirely |
| 8 | WhatsApp MSIX launch was never verified; a silent deep link was reported as an opened chat | `app_registry.wait_for_window`, `open_whatsapp_chat` |
| 9 | Stale study session (36 h old FOCUS) blocked every new session | `engine._restored_session_is_stale` |

---

## 2. The measured timeline that explains bug 1

Per-0.5 s SMTC + window-title sampling after clicking the correct result:

```
 0.0s .. 10.6s   found=False playing=False  window='YouTube'
11.1s            found=True  playing=True   title='Kesariya - Brahmastra | ...'
```

The old code waited 7.5 s for `is_playing`, gave up 3.6 s early, and
`play_youtube_video` fell through to `open_in_pwa`, which **creates** a window
rather than navigating the open one. That is why the count went 1 → 2 → 3.

Fix: a click only has to *navigate* within `_YT_NAVIGATE_WAIT_S` (4 s). Audio is
confirmed afterwards by `_confirm_youtube_playback` on a daemon thread, so it
costs no reply latency.

## 3. The search-submission bugs (2, 3, 4)

Measured failures, all on this machine:

| Symptom | Cause |
|---|---|
| `kesariya` searched as `kesariya slowed reverb` | a bare Enter accepts the highlighted suggestion |
| `kesariya` then `despacito` searched as `kesariyadespacito` | the field keeps its old text |
| `kesariya` searched as `kesari lala song` | keystroke timing + suggestion list |
| a correct paste was rejected as `kesariyd` | WinRT OCR reads the trailing `a` as `d` |

`_youtube_submit_search` now pastes via the clipboard, verifies the field content
with `_youtube_texts_match`, submits, and verifies the **results page** belongs to
that exact query, retrying up to 3 times.

`_youtube_texts_match` is deliberately *not* the video matcher. Measured:
`partial_ratio("keiserie", "...Keiseries...") = 88`, the same as a genuine
"kesariya" match, so no fuzzy threshold can separate songs. Fuzzy tolerance is
used only to read our own typed text back off the screen.

## 4. The false-positive success (5, 6, 7)

`logs/buggu_debug.log`:

```
YOUTUBE_SEARCH opened result 'tum hi ho'          <- the header field, not a result
YOUTUBE_SEARCH played a different title 'Luis Fonsi - Despacito ft. Daddy Yankee'
```

Two independent faults:

* `_youtube_pick_result` scored `'tum hi ho'` (the search field, y≈237) as a
  perfect match for the resolved title and clicked it. It sits above the filter
  chips; results never do. The floor is now anchored on the chips' own y.
* Step 4 returned `True` as soon as any SMTC session played, even with the wrong
  title. Success now requires the click to navigate: a player timecode appearing
  where a verified results page had none, or SMTC playing a title with
  `_yt_match_score >= 0.5`.

A non-navigating click is retried once before the caller falls back to the exact
watch URL.

## 5. Study Mode and Sleep Mode (re-verified)

Run against a throwaway DB, never the live one:

```
study=True  sleep=True
```

* Study: start → FOCUS, duplicate start refused, ticks advance, pause/resume,
  voice query, abort, restart does not resurrect, start-after-abort opens SETUP.
* Stale session: a 36 h-old FOCUS session blocked every new session; sessions
  older than `max(duration × 1.5, 12 h)` are closed as COMPLETED with
  `session_auto_closed`, history preserved. Control: a 10-minute-old session is
  still restored.
* Sleep: `cloud_upload_allowed` blocks SLEEPING/IDLE without wake; `enter_sleep_mode`
  sets `_sleeping`, segmenter `_mode="sleeping"`; `sleep_buggu()` works;
  `_run_wake_from_sleep` restores awake; a SLEEPING `UTTERANCE_READY` is dropped
  locally without raising.

## 6. WhatsApp (MSIX), measured

The blocked item assumed a `Program Files` path check. There is none — the real
fault was different and worse: success was claimed without verification.

Measured facts:

| Check | Result |
|---|---|
| Start Menu entry | `5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App` (MSIX, no `WhatsApp.exe`) |
| `HKCR\whatsapp` | exists, `URL Protocol` set, **no `shell\open\command`** |
| AppxManifest | registers `whatsapp`, `whatsapp-smb`, `tel`, `ms-voip-call` |
| `os.startfile("whatsapp://send?phone=...")` | raises nothing; window appears at **t+1 s** |
| `open_whatsapp_chat` live | reply 0.74 s, window `(656618, 'WhatsApp')`, foreground `'WhatsApp'` |

So the deep link works. It is no longer *assumed* to work: `os.startfile` failure
falls back to the registered AUMID, and success is only reported after
`app_registry.wait_for_window("whatsapp", timeout=8.0)` finds a real window.

## 7. Verification

```
pytest tests -p no:cacheprovider
  243 passed, 22 deselected, 25 subtests passed in 55.18s

tools/check_undefined_names.py
  undefined-name findings: 0

main.py --selftest
  10/10 PASS (Porcupine disabled: user declined, hotkey wake)

tools/audit_secret_egress.py
  plaintext secret hits: 0
  contacts DB: enc: values=512, plaintext long-digit values=0
  failures: 0
```

End-to-end, three songs in one window, three consecutive clean runs:

| run | kesariya | despacito | tum hi ho | windows | verdict |
|---|---|---|---|---|---|
| 1 | right, playing | right, playing | right, playing | 1 | PASS |
| 2 | right, playing | right, playing | right, playing | 1 | PASS |
| 3 | right, playing | right, playing | right, playing | 1 | PASS |

Reply latency: 7.2–17.4 s depending on how many search retries the OCR needs.

## 8. New tests

| File | Tests | Pins |
|---|---|---|
| `tests/test_phase9_youtube_reuse.py` | 23 | reuse vs spawn, whole-word matching, header line never picked, no-nav click is not success, resolver best-of-N |
| `tests/test_study_session_restore.py` | 9 | stale-session close, age factor, history preserved, live control |
| `tests/test_whatsapp_launch.py` | 4 | no window ⇒ no success claim, window ⇒ success, MSIX AUMID launch |

## 9. Still simulated or unverifiable

* Live UIA clicks inside WhatsApp (send/call buttons) — code paths exist, the
  message actually being sent is not verifiable without messaging a real person.
* Google Meet auto-join and Spotify playback.
* Wake word "Hey Buggu" — user declined Picovoice; hotkey/click only.
* `tests/test_phase2_speaker.py`, `test_phase2_quality_gate.py` need SAPI voices
  beyond David/Zira; `test_aec_protocol.py` needs a loopback device.
* MV3 extension bridge not connected (port 8765 closed); CDP ports 9222/9223
  closed, so CDP navigation is unavailable — the OCR/keystroke path is what runs.
* No `YOUTUBE_API_KEY`: search is yt-dlp (`ytsearch5`, ~1.8 s per query).

## 10. Repo state

`git` root is `C:\` with zero commits; all Phase 9 changes are uncommitted.
`data/.env.keyring_backup.dpapi` still exists — deleting it is the user's call.
