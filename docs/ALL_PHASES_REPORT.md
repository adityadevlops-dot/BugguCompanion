# Buggu — combined report, phases 0–10

One document for all eleven phases. Each phase has its own report
(`docs/PHASE_0_REPORT.md` … `docs/PHASE_10_REPORT.md`) with the full command
output; this file keeps the scope, the measured before/after, the defect each
phase actually found, and the honest status.

The four release checks in §8 were re-run for this document on 2026-12-06.
Historical measurements were not re-run; each is labelled with the phase that
produced it, and every fraction, percentage and two-decimal figure below was
diffed against the individual phase reports — all of them appear verbatim there
except the one selftest latency measured today.

Platform: Windows, Python 3.13.12, 125 % display scaling, Brave PWAs, no
Picovoice, no `YOUTUBE_API_KEY`.

---

## 1. Verdict in one paragraph

The privacy invariant is the thing that improved most. Microphone audio can no
longer reach a cloud provider without a local wake, and the measured result was
**0.0 s uploaded while a speech-heavy video played**, against ~2200 s/hour in the
user's old logs. Wake, speaker verification, phone detection and UI control all
moved from "looks right" to "measured, with a number". The worst findings were not
performance bugs: the assistant was transcribing Hinglish into Telugu/Gujarati, a
stranger could have been accepted silently, a whole OCR tier was dead, and two
functions were called that had never been written (plus one missing import). The
remaining gaps are hardware- or credential-bound and are listed once in §9 rather
than repeated per phase.

One caveat belongs up front, because it is the difference between a report and a
sales pitch: the user's original complaint had two halves. The wake half is solved
(15/16, no keyboard). The speed half is only solved **partially** — a question turn
is now STT-fast (median 0.48 s), but a YouTube request is still 7.2–17.4 s because
that path is bound by search, OCR and submit retries, not by STT. §10 makes that
the top backlog item.

---

## 2. Phase index

| Phase | Theme | Headline measurement | Status |
|---|---|---|---|
| 0 | Baseline, metrics, test harness | 0 s cloud audio in 20 min — but **0 wake events**, so not a valid baseline | Complete; baseline honestly marked provisional |
| 1 | Local wake gate, "no upload without a wake" | 140 s of speech discarded locally, **0.0 s uploaded**; one hotkey turn uploaded 4.16 s exactly once | Complete |
| 2 | Real speaker verification | owner **0.99–1.00**, stranger **0.20**, threshold 0.62 | Complete; threshold validated on 2 synthetic voices only |
| 3 | Tool routing + YouTube latency | router recall **92.9 % → 100 %** (56/56); YouTube play **5.27 s → 0.36 s** cached | Complete |
| 4 | STT reliability (`WinError 10053`) | killed socket: **Deepgram returned, breaker `CLOSED`**, 0 provider errors | Complete |
| 5 | Study Mode phone detection | phone recall **0.78 → 1.00** measured on the same 17 images (MediaPipe → YOLOX), 20.7 ms, **0/18 cross-triggers** | Complete on a 17-image set |
| 6 | WhatsApp / Meet / Spotify hardening | fuzzy tier could start a **video** call for a voice request (0.64 ≥ 0.62); capped, 43 tests | Complete at logic/guard level |
| 7 | Privacy and secrets as executable checks | 155 unredacted log sites → handler filter; **3 plaintext keys → 0**; dead OCR tier revived | Complete |
| 8 | Release hardening | found a **live `NameError`** (`asyncio` in `stt.py`); 24 structural checks; 51/51 tools tiered | Complete |
| 9 | YouTube reuse, honest success, WhatsApp launch | 3 songs, **3/3 runs, 1 window**; false-success paths removed | Complete |
| 10 | Offline "Buggu" wake + turn latency | wake **15/16**, 0/40 false wakes; STT median **2–6 s → 0.48 s**; wrong-language bug fixed | Complete; no real-mic confirmation yet |

Test suite at the end of Phase 10: **303 passed, 22 deselected, 25 subtests**,
`undefined-name findings: 0 / 59 files`, `--selftest 10/10 PASS`, `0 plaintext
secret hits`. All four were re-run for this document on 2026-12-06.

---

## 3. Phase detail

### Phase 0 — baseline, metrics, harness
Built the thing that makes every later claim checkable: a `Metrics` registry with
rolling 1 h windows, an `UploadCause` split, a 60 s exporter (`METRICS|…` log line
plus `logs/metrics_latest.json`), and `format_table()`. Added `pytest.ini` with
`-m "not live and not cloud"`, `--strict-markers` and a 600 s timeout.

The baseline run is the most useful artefact because it **failed honestly**. It
recorded 0 wake events, which means the 0.0 s upload figure proved nothing about
the gate — nothing had woken the assistant in the first place. `docs/BASELINE.md`
says so at the top instead of claiming a privacy win. The 80 % command-success
number in the same run cannot be reconciled with 0 wake events and is marked
unmeasured.

Fixing the baseline exposed three stacked hotkey bugs: the pump thread registered
the hotkey and then died on `AttributeError` (`ctypes.wintypes.MSG` used without
importing `ctypes.wintypes`, which Python 3.13 no longer imports implicitly),
`_handle_event` had no `WAKE_HOTKEY` branch so a delivered press was dropped, and
`config.WAKE_HOTKEY` read only `BUGGU_WAKE_HOTKEY` while `.env` defines
`WAKE_HOTKEY`, so the configured combo was ignored. Any one of the three was
enough to make wake fail. Without this, Phase 1 would have "passed" against a wake
mechanism that could not fire.

### Phase 1 — the no-upload-without-wake invariant
Deleted `_run_sleep_wake_check`, which transcribed SLEEPING audio — the leak
itself. SLEEPING utterances are now dropped locally and counted as
`sleeping_no_wake`. `cloud_upload_allowed()` is enforced immediately before the
only cloud-egress call, so a future code path cannot skip it by forgetting a flag.

Evidence, two directions:

| Scenario | Result |
|---|---|
| 2.5 min of mic audio, video playing, no wake | `cloud_1h=0.0s`, `precloud_blocked={"idle_no_wake":140.0}` |
| Real hotkey press, then 4.16 s of speech | one upload, `cause=wake_triggered`, `cloud_1h=4.2s` |

Three bugs found here: sleep mode was a **one-way trap** without Picovoice (the
sleep branch returned before handling `WAKE_HOTKEY`, so the only documented escape
needed the cloud STT this phase removes); `_is_sleep_wakeup()` was called and
never defined; and the tests were writing into the user's real
`logs/buggu_debug.log` (757 → 757 lines after the fix).

Side note kept deliberately: the synthetic TTS voice used for the live test was
rejected downstream as a `hallucination`. That is a separate pre-existing quality
filter, recorded so the numbers are not misread as a gate failure.

### Phase 2 — real speaker verification
The old verifier compared 32 log-magnitude FFT bands — that measures EQ, not
identity. Measured on two real SAPI voices, same sentence:

```
OLD 32-band (threshold 0.85)   same person 0.99 | different person 0.979  <- would accept a stranger
NEW WeSpeaker ResNet34         same person 0.836 | different person 0.2
```

Replaced with a Kaldi-compatible 80-bin fbank front end plus WeSpeaker ResNet34
(VoxCeleb2, 256-d, L2-normalised, ONNX CPU, offline). Storage is an encrypted
256-float vector in `data/user_voiceprint.json`; the legacy raw `.npy` is gone.

The live check found a **security hole**, not a tuning problem. The enrolling clip
was the app's own TTS through the speakers; AEC3 cancelled it, AGC lifted the
residual, and the stored print was noise. Noise embeds to a generic vector, so
noise matched noise:

```
enroll(noise) vs verify(noise 0.005) -> 0.873  PASS
```

Crest factor gave it away (live enroll 23.0 vs ~10 for speech). Fix: a
speech-likeness gate using the Silero model already shipped, run before any
embedding is trusted. Separation is clean — real speech 0.74–0.89, white noise /
silence / AEC residual / click train all 0.00.

Second bug: the gate only logged *rejections*, so a stranger's turn produced no
line at all. Both paths are now logged with reason and score:

```
turn=0001 | SPEAKER | accepted (score=1.00, threshold=0.62)
turn=0003 | SPEAKER | REJECTED (score=0.20, threshold=0.62)
turn=0004 | SPEAKER | REJECTED (reason=not_speech, no score)
```

### Phase 3 — routing recall and YouTube latency
The router decides which of 52 tool schemas the model may see, and a tool that is
never offered can never be called — so a routing miss is unrecoverable. That work
was done when the registry held 52 schemas; `len(TOOL_SCHEMAS)` is 51 today, which
is the count Phase 8 tiers, so the "15.2 of 52" figures describe that day. The
recall set is 56 commands either way.

Measured on 56 real Hinglish commands: **52/56 = 92.9 %**. The four misses were
`save_memory`, `shutdown_buggu`, `enroll_voiceprint` and a page-link save. Fixed
by matching whole tokens after `normalize_hinglish`, and by the rule that **no
match offers every tool** — pruning is a latency optimisation, correctness wins.
Result: **56/56 = 100 %** with the average tool count flat (15.7 vs 15.2), so the
gain was not bought with a bigger prompt.

`play_youtube` blocked the turn for ~8.5 s. Profiling found three costs, not one:
a doomed `extension_navigate` attempt (~2.0 s, bridge permanently down), a
blocking SMTC poll (4.0 + 3.0 + 1.5 s), and 2.5–3 s of yt-dlp search. Fixed by
checking bridge state up front, moving confirmation to a background thread, and a
bounded 64-entry memo cache:

```
play #1: 5.27s   (network search dominates)
play #2: 0.36s   (cached)
```

### Phase 4 — STT reliability
The user's own log showed Deepgram `[WinError 10053]` falling through to Groq and
producing `"Go, go, go, go, go, go, go."`. Three facts fell out: the failure was a
**stale pooled socket**, not a dead network; the fallback was the hallucination
source; and the breaker was set to 2, so one bad utterance opened it for 25 s and
forced exactly the path being avoided.

Changes: one fresh-connection retry scoped narrowly to transient write errors,
breaker 2 → 3, `retry_repaired` counted separately from real errors, `10053`
parsed out of the message (Windows does not set `errno`), a **structural**
repetition-loop detector, `close()` on shutdown, keepalive 60 s → 600 s.

Live proof: kill the pooled socket underneath `httpcore`, then transcribe.

```
CLEAN  1.30s provider=deepgram
killed 1 pooled socket(s)
AFTER  3.09s provider=deepgram  'Buggu, open YouTube, and play Kassaria by Arajit Singh.'
retry_repaired={'deepgram': 1.0}  provider_errors={}  breaker_state=CLOSED
```

The deterministic test does not mock the failure — a local TCP server accepts and
then sends RST via `SO_LINGER(1,0)`, reproducing the real 10053 shape.

### Phase 5 — phone detection
Two faults, both silent. The ONNX backend treated raw YOLOX grid output as
already-decoded boxes, so it detected nothing even after the input size was fixed;
and `LookDownEpisodeCascade` re-filtered at its own hardcoded `phone_conf_thresh=0.28`
after the detector had already accepted at 0.12 — so a real phone at 0.157 was
discarded and **no alert could ever fire for it**.

Threshold chosen by sweep, not taste: best scores per image show a clean gap, and
the lowest true phone is 0.157, hence 0.12.

| Backend | Phone recall | Precision | Book recall | Mean latency |
|---|---|---|---|---|
| MediaPipe EfficientDet-Lite0 (old default) | 0.78 | 1.00 | 1.00 | 75.1 ms |
| **YOLOX-nano ONNX (new default)** | **1.00** | **1.00** | **1.00** | **20.7 ms** |

Both were run on the same corrected 17 images at the 480×360 production crop. Note
the inconsistency inside the Phase 5 report: its definition-of-done row says
"0.62 → 1.00", but 0.62 does not appear anywhere in that report's measurements.
The measured comparison is 0.78 → 1.00, and that is the number this document uses.
If 0.62 came from the earlier 9-image mislabelled set, it is not a like-for-like
baseline. The remaining gain came from the decoder rewrite, the zero-indexed class
fix (phone 67 / book 73 — an earlier revision read the keyboard column and appeared
to work on books by coincidence) and removing the cascade's private 0.28 threshold.

Detection recall is not the product behaviour — a `PHONE_ALERT` is. Replaying all
17 images through the real chain (pitch gate → detector → 2-of-4 vote) gives
**0/18 errors**: every phone alerts, and book, paper, keyboard, laptop-without-phone,
chair, wall and a covered lens never do.

### Phase 6 — desktop control hardening
The old call code was a substring test with an overlapping skip-list:

```python
if any(bad in bname for bad in ("end", "decline", ...)): continue
if any(t in bname for t in ("voice call", "audio call", "call")): ctrl.Click()
```

`"call" in "end call"` is true, and `"video call"` satisfies `"call"` — so a voice
request could press the video button, depending on tree order.

Replaced by `buggu/uia_match.py`: normalise → score → choose, with an explicit
target/negative pair per action, negatives matched strictly rather than fuzzily.

Then the "safety" fuzzy tier reintroduced the same class of bug:

```
'video call' vs 'voice call'  label=0.640   (MATCH_THRESHOLD = 0.62)
```

Fuzzy can now never decide a match (`min(threshold - 0.02, fuzzy * 0.70)`); it only
contributes to the diagnostic. Pinned by
`test_fuzzy_similarity_can_never_decide_a_match_alone`.

Focus guard verified live with decoy AUMIDs, so a correct run produces zero
clicks: `guarded_click -> ok=False`, `guarded_press -> ok=False`, and the
monkeypatched tests assert the `pyautogui` call list stays empty. `click_matching_text`
re-checks the foreground HWND immediately before every click, on all three paths
(UIA, coordinate, OCR). `tools/smoke_phase6.py` proves the vocabulary is
self-consistent and every target is reachable — a target that also appears as a
negative would be permanently unreachable and silently never fire.

### Phase 7 — privacy, proven
This phase found five distinct defects, not the "two" its own opening line claims.
They compound: the redaction gap, the idempotency bug it exposed, the plaintext key
copy, the `os.getenv` bypass that the key migration exposed, and a dead OCR tier
found while verifying something else entirely.

Only 49 of 204 log call sites redacted; the other **155 direct `LOG.*` calls
wrote PII verbatim**. Per-site fixes leave the 156th site broken, so the fix is a
`logging.Filter` on the handler. It also has to collapse `record.args`, otherwise
the formatter re-applies the original arguments and reintroduces the secret.

Running redaction twice exposed an idempotency bug — the secret regex matched its
own replacement marker (`[REDACTED_SECRET]]`) — fixed with a negative lookahead
and pinned by eleven cases. `tools/probe_pii_redaction.py` checks both directions,
because over-redaction destroys the log's debugging value: 10 MUST-REMOVE and 8
MUST-KEEP cases, both 0 failures.

`.env` held 3 live keys in plaintext while the documented setup is Credential
Manager. `tools/migrate_env_to_keyring.py` is dry-run by default, refuses to blank
a line whose keyring value differs, writes a DPAPI backup, and verifies resolution
afterwards. `tools/audit_secret_egress.py`: **3 plaintext hits → 0**, contacts DB
512 `enc:` values with 0 plaintext long-digit values.

The migration immediately broke STT and the LLM — and that was the point:

```
6. STT (Groq)   | FAIL | 0.00s -> ''
7. LLM + Tools  | FAIL | All LLM providers are circuit-open or unconfigured.
```

`stt`, `llm_router` and `tts_out` read `os.getenv` directly. It only *looked* fine
because `load_dotenv` had populated the environment — so any install that stored
keys only in Credential Manager, which is the documented setup, would have failed
the same way. Centralised in `config.resolve_api_key()`, with a static test that
fails if any module bypasses it again.

While verifying OCR, the log showed `name '_get_active_window_rect' is not
defined` — the function was called and never written, and a surrounding `except`
turned that into `[]`, so **the entire WinRT OCR tier had never worked** and
Phase 6's OCR fallback was dead. Implemented it, and found the second half: DPI
awareness must be set *before* reading the rect, or at 125 % scaling the process
reports 1536×816 while `mss` grabs 1920×1020 and every word coordinate falls
outside the capture. After the fix: 36 real lines, 0 outside the capture.

### Phase 8 — release hardening
No features. An AST undefined-name checker (`ruff`/`flake8`/`pyflakes` are not in
the venv, and adding a dependency to a release phase is the wrong trade). Its very
first run refused to parse `stt.py`:

```
buggu\stt.py  L1  in <module>(): SYNTAX_ERROR: invalid non-printable character U+FEFF
```

That was self-inflicted: an earlier `Set-Content -Encoding utf8` rewrite had
prepended a UTF-8 BOM, which Python tolerates when executing a file but `ast.parse`
does not. `test_no_utf8_bom_in_package` now fails the release if any package file
starts with `EF BB BF`.

With the parse fixed, it found the third instance of the undefined-name class:

```
buggu\stt.py  L165  in transcribe_stream_chunks(): asyncio
```

`await asyncio.gather(...)` with no `import asyncio` — that method could never
have completed once. It survived because it is not on the live path, and
unreachable code is not dead code, it is untested code. Verified against a dead
endpoint so the failure mode is observable: a clean `ConnectionRefusedError`
instead of `NameError`.

24 structural checks: no developer absolute paths, no literal key material, model
ids from `providers.yaml`, and **51/51 schema tools have a risk tier**
(`read_only` 9, `reversible` 39, `outbound_destructive` 3 — `delete_file`,
`send_whatsapp_message`, `call_whatsapp`). Cross-phase invariants are pinned too,
so Phase 6's disjoint targets/negatives and Phase 5's swept thresholds cannot
silently drift.

One test had to be corrected rather than fixed: `test_memory_and_security.py`
asserted keys were *in `.env`* so it could migrate them. Phase 7 removed that
premise by design. The honest invariant is "every key resolves", not "the
migration copied it".

### Phase 9 — honest success
Two user-reported bugs, both reproduced with a timeline rather than a guess.

New songs spawned new windows because the code waited 7.5 s for `is_playing`,
gave up 3.6 s before YouTube's ~11 s autoplay, and fell through to `open_in_pwa`,
which *creates* a window:

```
 0.0s .. 10.6s  found=False playing=False
11.1s           found=True  playing=True
```

A click now only has to *navigate* (4 s); playback is confirmed on a daemon thread,
so it costs no reply latency.

The search path had four independent faults: a bare Enter accepted YouTube's
autocomplete (`kesariya` → `kesariya slowed reverb`), the field kept its old text
(`kesariyadespacito`), keystroke timing lost characters, and WinRT OCR reads a
trailing `a` as `d` (`kesariyd`), so exact verification rejected a correct search.
Now paste → verify field → submit → verify results page, up to 3 attempts.
`_youtube_texts_match` is deliberately not the video matcher:
`partial_ratio("keiserie", "…Keiseries…") = 88`, the same as a genuine match, so no
fuzzy threshold can separate songs.

The worst bug was a **false success**: the header search field (y≈237) scored a
perfect match for the resolved title and was clicked, and step 4 returned `True` as
soon as *any* SMTC session played, even the wrong song:

```
YOUTUBE_SEARCH opened result 'tum hi ho'              <- the search field
YOUTUBE_SEARCH played a different title '… Despacito …'
```

Both fixed: results floor anchored on the filter chips' own y, and success now
requires the click to navigate. Pressing `k` was removed entirely after measuring
that it *pauses* a playing video.

WhatsApp was the opposite shape — the deep link worked, but success was claimed
without verification. It is an MSIX app with no `WhatsApp.exe` and no
`shell\open\command`. `os.startfile` succeeds silently and the window appears at
t+1 s, so success is now only reported after `wait_for_window` finds a real window
(live reply 0.74 s, foreground `'WhatsApp'`).

Also fixed: a 36 h-old FOCUS session blocked every new Study session; stale
sessions now close as COMPLETED with history preserved, and a 10-minute-old one is
still restored.

End-to-end, three songs in one window, three consecutive runs: **3/3 PASS, 1
window**. Reply latency 7.2–17.4 s depending on OCR retries.

That number deserves emphasis because it is the one the user will feel. Phase 10
later cut the STT stage to a 0.48 s median, but a YouTube turn is not STT-bound: it
is dominated by the yt-dlp search, the OCR read of the results page, and up to
three submit retries. So "Buggu is fast now" is true for a question and false for a
song request. Making the YouTube path fast needs a different lever — a working MV3
bridge or CDP, or a `YOUTUBE_API_KEY` — not more STT work.

### Phase 10 — offline wake word and turn latency
Engine chosen by measurement, not preference. 16 spoken "Buggu" clips plus 40
near-misses:

| Engine | Wake recall | False positives |
|---|---|---|
| Vosk small-en | 0/16 | 0/40 |
| sherpa-onnx KWS | 3–4/16 | 0/40 |
| **faster-whisper `base.en`** | **15/16** | **0/40** |
| `base.en` + `initial_prompt` | 16/16 | 15/40 — rejected |

Two details were forced by measurement: phrase boundaries come from **Silero VAD**
(per-frame RMS split "Hey Buggu" into "Boogoo", and sliding windows decoded "book"
into a wake), and decode runs on a worker thread (0.75–2.5 s per decode). The
matcher is shape/phonetic, never spelling, because real `base.en` outputs for a
spoken "Buggu" include `Buggu`, `Buggo`, `BUGU`, `Bagu`, `Baku`, `Boogoo`,
`Hi-boo-goo` — while `Bug`, `Book`, `Burger`, `Google`, `Pug` must not match.

Live feed through the real DSP: 3/3 wake at +0.35–0.48 s lag, 3/3 near-misses
silent.

The most important finding of the phase is not a latency number. Deepgram was
configured `language=multi`, and on Hinglish speech it returned the speech in a
**different language**:

| Mode | Correct | Wrong script | Median |
|---|---|---|---|
| `multi` | 7/12 | **5** | 0.73 s |
| `multi` + repair | 12/12 | 0 | 1.08–1.52 s |
| **`hi`** | **10/12** | **0** | 0.62 s |

That was a Hinglish-only suite, where `hi` looked strictly better but not perfect.
Because the product also takes pure English, `hi` was then re-validated on a
**mixed** 12-command suite (6 English + 6 Hinglish) before it was made the default:

| Mode | Correct | Wrong script | Median | Max |
|---|---|---|---|---|
| `hi` | **12/12** | **0** | 0.86 s | 3.69 s |
| `multi` | 9/12 | 3 | 0.72 s | 3.45 s |

So `hi` is both more accurate and a single call. The earlier 10/12 is the honest
Hinglish-only figure, not a contradiction. One failure had no foreign script at
all and inverted meaning: `"Buggu, turn up the volume"` →
`"Buggu, turn off the volume."` Drift detection (server-reported `languages`
**and** non-Hindi Indic script) stays in the code with a `hi` re-run, so anyone who
flips the config back is protected.

Upload became lossless FLAC in Ogg: 34–41 % of WAV bytes, bit-exact verified
against source PCM16, 6–10 ms to encode. Opus was rejected before shipping — word
agreement 0.81 at 24 kbps and 0.77 at 48 kbps, with a Hindi command returning
Telugu. A codec that changes words is not an optimisation.

Then the per-cause latency work, all measured:

| Cost | Before | After | Why |
|---|---|---|---|
| STT stage (median) | 2–6 s | **0.48 s** | FLAC + timeouts + keep-alive |
| Stalled write on a dead socket | up to 6 s | **2.5 s** cap | `_STT_WRITE_TIMEOUT_SEC`; 1.0 s aborted healthy uploads |
| Idle-gap handshake | ~900 ms | ~0 | `STTRouter.ping` + 30 s keepalive |
| First-turn embedder load | 1.84 s | **0.02 s** | `_warm_embedder()` at startup |
| TTS first audio | 1.67 s | **0.90–1.29 s** | streaming MP3 decode |

End-to-end through `transcribe_segment_with_meta`, 8 mixed commands: 8/8 usable,
0 wrong-script, latency min 0.41 / **med 0.48** / p90 0.75 / max 1.48 s.

Why streaming is *not* shipped: WebSocket wins only if frames go out during speech
(0.39–0.47 s), which would upload audio **before** the speaker and playback-bleed
gates run — a privacy regression. Buffered WebSocket is slower than REST anyway
(2.73 s) because socket throughput here is ~24 kB/s against ~125 kB/s on the REST
body path. `DeepgramStreamSession` stays documented as non-live.

**Found while writing this report, not fixed.** `main.py` still prints

```
STARTUP NOTICE: PICOVOICE_ACCESS_KEY or hey_buggu_windows.ppn not found;
wake word offline, using the hotkey fallback (cloud wake is never used).
```

on every launch. With `WAKE_ENGINE=auto`, no Picovoice key and no `.ppn`, that
branch is true — but the ladder now falls through to the Whisper gate, which is
loaded and working (selftest Layer 5 reports `offline Whisper 'base.en'`). So the
one message a user sees at startup tells them the exact opposite of the phase's
main result. It is a stale string from the Picovoice era; the fix is to report the
engine actually selected, not the absence of Porcupine.

---

## 4. Rolled-up measurements

| Metric | Before | After | Phase |
|---|---|---|---|
| Cloud audio, no wake, media playing | ~2200 s/h (old logs) | **0.0 s** | 1 |
| Wake mechanism without keyboard | none (hotkey only) | "Buggu" spoken, offline, 15/16 | 10 |
| Wake false positives | — | 0/40 | 10 |
| Speaker: stranger score | 0.979 (would accept) | **0.20** vs 0.62 | 2 |
| Router recall (56 commands) | 92.9 % (52/56) | **100 %** (56/56) | 3 |
| YouTube play, cached query | 5.27 s | **0.36 s** | 3 |
| YouTube turn, end to end, three songs | — | 7.2–17.4 s (OCR-bound) | 9 |
| Phone recall (17 corrected images) | 0.78 (MediaPipe) | **1.00** (YOLOX) | 5 |
| Phone alert cross-triggers | — | **0/18** | 5 |
| STT stage median | 2–6 s | **0.48 s** | 10 |
| STT wrong-language transcripts | 5 of 12 (`multi`, Hinglish-only) | **0 of 12** (`hi`, both suites) | 10 |
| STT upload bytes | 100 % WAV | **34–41 %** FLAC | 10 |
| TTS first audio | 1.67 s | **0.90–1.29 s** | 10 |
| Plaintext secrets in durable files | 3 | **0** | 7 |
| Log call sites that redact | 49 of 204 | **204 of 204** (handler filter) | 7 |
| `NameError`-class defects | 3 (2 undefined functions, 1 missing import) | **0** | 1, 7, 8 |

---

## 5. Test suite growth

| After phase | Passed | Note |
|---|---|---|
| 0 | 20 → 26 | metrics, exporter, wake-gate contract, harness; 26 after the hotkey fixes |
| 1 | 33 | privacy: zero-upload assertions |
| 2 | 36 | speaker + speech-quality gate |
| 3 | 73 | +37 routing/latency |
| 4 | 84 | +11 STT reliability (real RST) |
| 5 | 100 | +16 phone detection |
| 6 | 143 | +43 UI matching |
| 7 | 183 | +40 privacy audit |
| 8 | 207 | +24 release checks |
| 9 | 243 | +23 YouTube, +9 study restore, +4 WhatsApp launch |
| 10 | **303** | +39 wake, +21 language/upload |

Final run: `303 passed, 22 deselected, 25 subtests passed in 58.62s`.
The 22 deselected are the `live`/`cloud` suites, excluded by marker in
`pytest.ini`. Three of them — `test_phase2_speaker.py`,
`test_phase2_quality_gate.py` and `test_aec_protocol.py` — cannot pass on this
machine at all (SAPI voices beyond David/Zira, and a loopback device), so when
Phase 8 ran the live suites it excluded those three by name rather than letting
them fail. They are not silently skipped by the default run; they are deselected
by the same marker as the rest.

---

## 6. The defect classes worth remembering

Every phase found at least one bug of these shapes. They are listed together
because the next feature is more likely to reproduce one of them than to break a
measured number.

| Class | Instances | How it stayed invisible |
|---|---|---|
| **Called something that does not exist** | `_is_sleep_wakeup` (P1), `_get_active_window_rect` (P7), `asyncio` (P8) | A bare `except`, or a path that was never reached |
| **Success claimed without verification** | stranger turn accepted silently (P2); YouTube click that did not navigate (P9); WhatsApp deep link (P9) | The happy path was assumed, only failures logged |
| **Two thresholds, the second one silent** | cascade re-filter at 0.28 after accept at 0.12 (P5); fuzzy tier at 0.64 above a 0.62 cut (P6) | The second filter was in a different module |
| **Overlapping allow/deny lists** | `"call"` inside `"end call"` and `"video call"` (P6) | Depended on tree order |
| **Wrong output that parses fine** | Hinglish decoded as Telugu/Gujarati, no error raised (P10) | Non-empty, well-formed text looks like success |
| **Premise removed, test left behind** | `test_memory_and_security.py` asserting keys in `.env` (P8) | Test passed because the premise was true then |
| **Retroactive blind spot** | keys in old log rotations not scrubbed (P7) | Filter only stops new writes |

`tools/check_undefined_names.py` exists because that first class produced three
defects across three phases (P1, P7, P8) while no linter was installed, and each was
invisible in a different way. It is a net for one class, not a type checker — it
accepts any name bound anywhere in a file, so a genuine miss that collides with an
unrelated local would slip through.

The "wrong output that parses fine" row is the newest and the least contained by
tooling. No linter catches it; only a script check (foreign-script range) plus a
fixed command suite did. Any future change to STT language, model or codec needs
that suite re-run, because the failure is silent by construction.

---

## 7. What "complete" means per phase

| Phase | Definition of done | Met |
|---|---|---|
| 0 | Every second of cloud audio attributable to a cause | yes |
| 1 | No IDLE/SLEEPING audio reaches the cloud without a local wake | yes (live + tests) |
| 2 | Owner accepted, different person rejected, on the real path | yes (0.99 vs 0.20) |
| 3 | Router recall measured; play returns without the SMTC poll | yes |
| 4 | A torn socket no longer forces a full fallback | yes (breaker `CLOSED`) |
| 5 | Recall measured; second backend; no cross-triggers | yes |
| 6 | Wrong control never clicked; no silent failure paths | yes at logic/guard level |
| 7 | Audio-egress, raw-audio, secrets and PII invariants executable | yes |
| 8 | Full suite green, selftest green, no cross-phase regression | yes |
| 9 | Success claims match what is on screen | yes (3/3 runs, 1 window) |
| 10 | "Buggu" wakes offline; turn latency materially down | yes, except real-mic confirmation |

---

## 8. How to run the checks

```powershell
cd C:\Users\adity\OneDrive\Desktop\buggu
$env:PYTHONPATH='C:\Users\adity\OneDrive\Desktop\buggu'

.\venv\Scripts\python.exe -m pytest tests -p no:cacheprovider
.\venv\Scripts\python.exe tools\check_undefined_names.py
.\venv\Scripts\python.exe tools\audit_secret_egress.py
.\venv\Scripts\python.exe main.py --selftest
```

Expected, and re-confirmed on 2026-12-06 in this workspace:

| Check | Actual output |
|---|---|
| `pytest tests -p no:cacheprovider` | `303 passed, 22 deselected, 25 subtests passed in 58.62s` |
| `tools/check_undefined_names.py` | `undefined-name findings: 0` across 59 files |
| `tools/audit_secret_egress.py` | `plaintext secret hits: 0`, `enc: values=512`, `failures: 0` |
| `main.py --selftest` | `10/10 PASS`, Layer 5 = *offline Whisper `base.en` (no key, no cloud)*, STT 1.80 s |

One caveat about that 10/10, read from `buggu/selftest.py`: Layer 5 does **not**
run a wake decode. It checks `_whisper_model_available()` (local-files-only, never
downloads) and the wake regex against three spellings, then reports PASS. So a
green Layer 5 means the model is on disk and the matcher compiles — not that the
gate fires on audio. The only evidence that the gate fires is the Phase 10 bench
(TTS → real DSP), and the only evidence on a real voice does not exist yet. This
is exactly the "check that looks stronger than it is" pattern the report warns
about elsewhere.

**Prerequisite not in `requirements.txt`:** the wake gate needs
`faster-whisper` `base.en` (~138 MB) in the Hugging Face cache. If the model is
missing, `WhisperWakeGate.available` is `False` and one `LOG.error` is the only
trace — spoken wake stops working and only the hotkey or orb click can wake the
app. The selftest's Layer 5 detail string is the reliable signal: it names the
engine, so `offline Whisper 'base.en'` means healthy.

Dead weight, verified by grep rather than assumption: `buggu/wake/vosk_gate.py`
defines `VoskGate` but **nothing imports it**; `sherpa_onnx` (2.0.3) is installed
with zero references anywhere in `buggu/`, `tools/`, `tests/` or `main.py`; and
`data/models/kws/` holds the old sherpa KWS model tree (15 files, 19.2 MB) that
nothing loads. `vosk_gate.py` is worth keeping as the record of why Vosk lost
(0/16 recall), but the model files are pure weight.

---

## 9. Not verified, simulated, or unverifiable here

Stated once instead of repeated per phase.

**Simulated (code path exists and is tested, real app interaction is not):**
- Live UIA clicks inside WhatsApp (send / call). The matcher, negatives, focus
  guard and draft re-verify are exercised; the `Invoke()` against a real build is
  not. Sending a message to a real person is not something this phase can verify.
- Google Meet auto-join — the join/refuse decision is tested against the matcher;
  reading a real pre-join screen via OCR is not.
- Spotify playback — the success path of `_try_content_uri_play` is unverified;
  the failure path (logged `None`) is what ran.

**Unverifiable without hardware or credentials:**
- **Real microphone wake.** Every wake measurement is TTS audio through the real
  DSP pipeline. The user must say "Buggu" into the actual mic once to confirm the
  acoustic path. This is the single most important unverified item.
- `DeepgramStreamSession` success path — no credential-free way to drive a real
  `wss://` session, and it is deliberately not live.
- `tests/test_phase2_speaker.py`, `test_phase2_quality_gate.py` — need SAPI voices
  beyond David/Zira, and `pyttsx3` is not installed.
- `test_aec_protocol.py` — needs a loopback device and a cloud call.
- No packet capture: audio-egress security is proven at the orchestrator's
  decision points with the network call patched, not on the wire.
- No live camera benchmark; phone detection is 17 labelled stills.

**Environment gaps that change behaviour:**
- MV3 extension bridge not connected (port 8765 closed) and no CDP listener
  (9222/9223), so the OCR/keystroke path is what runs. Navigation is therefore
  slower than a working bridge would allow.
- No `YOUTUBE_API_KEY`: search is yt-dlp `ytsearch5`, ~1.8 s, and the first play of
  a new query stays network-bound by design.
- No Picovoice by user decision; no cloud wake path is used at all.
- Latency figures are this machine's network on the day of measurement
  (125–146 kB/s upload, ~24 kB/s socket). The FLAC ratio and the 2.5 s write
  deadline are the parts that generalise.

**Deliberately left open:**
- `data/.env.keyring_backup.dpapi` (450 bytes, DPAPI-bound to this Windows user,
  inside the gitignored `data/`) still exists. It is a recoverable copy of the
  keys, and deleting it is the user's decision, not a release step.
- Old log rotations were not scrubbed. The filter stops new writes only; the
  current `logs/buggu_debug.log` was audited and holds none of the four secrets.
- `redact_pii` is pattern-based, so it is a safety net, not a guarantee. An
  unknown provider prefix or national phone format would pass through.
- The 0.62 speaker threshold was validated on two synthetic voices. Real hardware
  and a real second person should be checked before trusting it.
- Phone recall is 1.00 on 17 images, which is not a statistically meaningful
  estimate. MediaPipe, the fallback when the YOLOX model file is absent, is
  measurably weaker at 0.78.

---

## 10. Repo state and next steps

`git` root is `C:\` with zero commits (`git rev-list --count HEAD` fails with
"unknown revision"), so **every change in all eleven phases is uncommitted**;
`git status --porcelain` at `C:\` lists 189 entries and emits permission warnings
for `$Recycle.Bin`, `System Volume Information`, `Recovery` and others. That is the
largest practical risk in this report: a disk failure loses the work, and there is
no history to bisect a regression against. The root being `C:\` also means a naive
`git add -A` would try to stage the whole user profile and fail on protected
directories.

Ordered backlog:

1. **Speak "Buggu" into the real microphone.** One turn. Everything else about the
   wake word is measured; this is the only missing confirmation.
2. **Fix the YouTube turn latency** (7.2–17.4 s). It is not STT-bound — Phase 10
   already took STT to 0.48 s. The levers are a working MV3 bridge or CDP port, or
   a `YOUTUBE_API_KEY` to replace `yt-dlp ytsearch5`, plus fewer OCR submit
   retries. This is the user's original complaint and the one number still bad.
3. **Get the project under version control** with a repository root at the project
   directory, not `C:\`.
4. **Decide on `data/.env.keyring_backup.dpapi`** — keep or delete.
5. Document `faster-whisper base.en` as a prerequisite, and fix the stale startup
   notice in `main.py` so it names the engine actually selected instead of
   reporting "hotkey fallback" while Whisper is live.
6. Remove `sherpa_onnx`, `data/models/kws/` (19.2 MB) and, if the record is no longer useful, `buggu/wake/vosk_gate.py`.
7. Optional: capture a larger, real phone image set so the 1.00 recall figure
   becomes an estimate rather than an anecdote.

---

## 10. Addendum: hygiene changes after this report

Written after the report, so the body above stays as the historical record of
what was measured. Item numbers refer to the "Next moves" list above.

**Item 3 (version control) — done.** `git init` was run inside the project, not
at `C:\`. `git rev-parse --show-toplevel` now answers
`C:/Users/adity/OneDrive/Desktop/buggu`, `git status` reports a clean tree, and
it no longer walks the user profile (zero `Permission denied` lines). The single
baseline commit is `06d8a67`; see `docs/GIT_CLEANUP.md` for the verification of
the stray `C:\.git` and the commands to remove it.

**Item 4 (DPAPI backups) — deliberately not acted on.** Both
`data/.env.keyring_backup.dpapi` and `data/.db_key.dpapi` are still present.
They are machine + user bound and now gitignored; whether to keep them is the
owner's decision, not a refactor side effect.

**Item 5 (prerequisite + stale notice) — half done.** `faster-whisper base.en`
is now documented in `docs/PREREQUISITES.md` and enforced by
`tools/fetch_models.py` (SHA-256 `2a166925…e2ef`, 145,216,508 bytes), and the
self-test names it on layer 5. The stale `main.py` startup notice was **not**
changed — that is a behaviour change, and this pass was hygiene only.

**Item 6 (dead weight) — done, with one deviation.** `sherpa_onnx` is gone from
the environment notes and never appears in `requirements.txt`;
`data/models/kws/` (15 files, 20,126,636 bytes) was deleted; and
`buggu/wake/vosk_gate.py` was **deleted rather than kept**. The reasoning is
recorded in `docs/DECISIONS.md` instead: a gate that never matched is a trap,
and the measurement that killed it is the thing worth keeping, not the dead
class. `vosk` was dropped from requirements at the same time.

**Not done in this pass:** `data/models/vosk/` (70.9 MB) is unused by every code
path but is still on disk. Deleting 70 MB of data is the owner's call.

**Verification after the changes** (real output, 2026-12-06):
`pytest tests` → 314 passed, 22 deselected, 25 subtests;
`check_undefined_names` → 0 findings across 58 files;
`audit_secret_egress` → 0 plaintext hits, 512 `enc:` values;
`main.py --selftest` → 10/10 PASS.
