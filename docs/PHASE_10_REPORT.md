# Phase 10 — Offline "Buggu" wake word, and the correctness/latency bugs found while making turns faster

Source of scope: the user's report — *"Buggu ka response slow hai, aur 'Buggu' bolne
par activate ho, keyboard wala kaam nahi hona chahiye."*

Every number below came from a command run on this machine. Where a result could
not be verified (no real microphone, no credentials, no hardware), it says so.

---

## 1. Summary

| # | What Phase 10 changed | Where |
|---|---|---|
| 1 | Wake word now works by speaking "Buggu" with no keyboard, fully offline | `buggu/wake/whisper_gate.py` |
| 2 | Wake engine chosen by measurement, not preference (Vosk 0/16 → Whisper 15/16) | `buggu/dsp.py` |
| 3 | **Hinglish commands were being transcribed in Telugu/Gujarati** — fixed | `stt.py`, `providers.yaml` |
| 4 | Wrong-language transcripts are now *detected* and repaired | `STTRouter._deepgram_drifted` |
| 5 | STT upload is lossless FLAC: 34–41 % of the bytes, multi-second stalls gone | `stt.encode_flac` |
| 6 | A dead pooled socket used to burn 6 s before the retry could even start | `_STT_WRITE_TIMEOUT_SEC` |
| 7 | STT had no keep-alive; every idle gap paid a ~900 ms TCP+TLS handshake | `STTRouter.ping` / `start_keepalive_ping` |
| 8 | First turn paid a hidden 1.84 s embedder load | `orchestrator._warm_embedder` |
| 9 | TTS first audio 1.67 s → 0.90–1.29 s by streaming the MP3 decode | `tts_out._stream_edge_tts` |

Net effect on the STT stage alone: **median 2–6 s → 0.48 s**, and the transcript is
now in the language the user actually spoke.

The bug in row 3 is the most important line in this report. It is not a latency
issue: the assistant was reading correct-speech commands as a different language,
so intent was wrong. It was found only because latency work made us look at
transcripts.

---

## 2. Wake word: engine choice by measurement

Constraint: no keyboard, no Picovoice (user declined), and no microphone audio
may leave the machine for wake detection.

16 spoken "Buggu" clips (TTS → real DSP pipeline, 16 kHz, 32 ms frames) plus 40
near-miss clips ("bug", "book", "burger", "google", "good morning", …):

| Engine | Wake recall | False positives | Note |
|---|---|---|---|
| Vosk small-en | 0/16 | 0/40 | "google"/"bug you"/"bugger" never matched; grammar mode collapsed to `hey`/`hi`/`[unk]` |
| sherpa-onnx KWS | 3–4/16 | 0/40 | tuned, still missed plain "Buggu" |
| faster-whisper `base.en` | **15/16** | **0/40** | chosen |
| `base.en` + `initial_prompt` biasing | 16/16 | 15/40 | rejected: prompting bought one recall point for 15 false wakes |

Two implementation details were forced by measurement, not taste:

* **Silero VAD decides phrase boundaries.** Splitting on per-frame RMS turned
  "Hey Buggu" into "Boogoo"; sliding fixed windows decoded "book" into a wake.
* **Decode runs on a worker thread.** `process(frame)` must never block the DSP
  thread; a decode is 0.75–2.5 s.

The matcher is shape/phonetic, never spelling, because these are real `base.en`
outputs for a spoken "Buggu": `Buggu`, `Buggo`, `BUGU`, `Bugu`, `Bagu`, `Baku`,
`Boogoo`, `Hi-boo-goo`. Near-misses that must not match: `Bug`, `Book`, `Burger`,
`Google`, `Pug`, `Boogie`, `Bugger`.

Live-feed result through the real DSP (`bench_wake_live.py`):

| Spoken | Result | Lag |
|---|---|---|
| "Buggu" | WAKE_DETECTED + UTTERANCE_READY | +0.35 s |
| "Hey Buggu" | WAKE_DETECTED + UTTERANCE_READY | +0.48 s |
| "Buggu, what is the time" | WAKE_DETECTED + UTTERANCE_READY | +0.48 s |
| "bug" / "book" / "let me check my email" | no event | — |

**Unverified:** no real-microphone test of the wake word exists. All wake evidence
is TTS audio pushed through the real pipeline. The user must speak it once to
confirm the acoustic path.

---

## 3. The wrong-language bug (rows 3 and 4)

Deepgram was configured `language=multi`. On Hinglish speech it returned the
speech in a *different language*. 12-command suite, same requests, only the
language setting changed:

| Mode | Correct | Wrong script | Median |
|---|---|---|---|
| `multi` | 7/12 | **5** | 0.73 s |
| `multi` + repair | 12/12 | 0 | 1.08–1.52 s |
| `hi` | 10/12 (Hinglish only) | 0 | 0.62 s |

Measured examples of `multi` output:

```
"Buggu, volume thoda kam karo"      -> "બૂગુ, વોલ્યુમ થોડા કામ કરો."   (Gujarati)
"Buggu, gaana band kar do"          -> "Buggu, దానా బంద్కడ్డు."        (Telugu)
"Buggu, kal ka reminder laga do"    -> "Buggu, కల్ కా రిమైండర్లుగాడు." (Telugu)
```

A second, worse failure has no foreign script at all — meaning was inverted:

```
"Buggu, turn up the volume"  multi -> "Buggu, turn off the volume."
```

Because the product also takes pure-English commands, `hi` alone could not be
assumed safe. Mixed suite, both modes, 6 English + 6 Hinglish:

| Mode | Correct | Wrong script | Median | Max |
|---|---|---|---|---|
| `hi` | **12/12** | **0** | 0.86 s | 3.69 s |
| `multi` | 9/12 | 3 | 0.72 s | 3.45 s |

So `hi` is now the configured primary (`providers.yaml`): it is both more
accurate and a single call. The repair path stays in `stt.py`, because the
detection is independently useful and it protects anyone who changes the config
back to `multi`.

Detection uses two signals, since either one alone has a false negative:

1. `alternatives[0].languages` — Deepgram's own detection (`['gu']`, `['te']`).
2. The transcript's own script — a non-Hindi Indic block is proof the decode
   language was wrong even if the server reports `hi`.

Verified on the real `STTRouter.transcribe` path, 12 Hinglish commands with FLAC
upload enabled: **12/12 correct, 0 wrong-script**.

Final end-to-end check through `transcribe_segment_with_meta` (the only function
that hands mic audio to a provider), 8 mixed English/Hinglish commands:

```
8/8 usable transcripts, 0 wrong-script, 0 filtered
latency min=0.41 med=0.48 p90=0.75 max=1.48
"Buggu, turn up the volume"  -> 'Buggu, turn up the volume.'      (was "turn off")
"Buggu, gaana band kar do"   -> 'Buggu, गाना बंद कर दो.'            (was Telugu)
"Buggu, open chrome"          -> 'Buggu, open Chrome.'             (was Telugu)
```

STT median for the turn is now **0.48 s** where the live log showed 2–6 s.

---

## 4. STT latency: what actually moved the number

Baseline problem: turns were 2–6 s in STT, while a raw request measured 0.35 s.

### 4.1 The stalled write (row 6)

Log evidence — the same turn paying the whole timeout before the healthy retry:

```
| STT | Deepgram transient WriteError (errno=10053) on attempt 1/2; retrying on a fresh connection.
| STT | Deepgram transient failure repaired by fresh-connection retry (attempt 2).   <- ~5 s later
```

Cause: a pooled socket the server had already dropped. The old 6 s write
deadline meant a dead socket consumed the *entire* turn before the retry began.
Measured idle-socket cost with a 6 s vs a shorter write deadline:

| write timeout | 2 s idle | 5 s | 10 s | 20 s | 40 s | 80 s |
|---|---|---|---|---|---|---|
| 6.0 s | 1.07 s | **4.83 s** | 1.77 s | 0.99 s | 1.38 s | 1.30 s |
| 1.0 s | 0.34 s | 1.16 s | 1.26 s | 1.10 s | 2.60 s | 2.33 s |

1.0 s was then measured to abort *healthy* uploads, so the shipped value is
**2.5 s** (`_STT_WRITE_TIMEOUT_SEC`), with the reasoning in the code comment:
`_STT_WRITE_TIMEOUT_SEC = 2.5`, `_STT_READ_TIMEOUT_SEC = 4.0`.

### 4.2 The upload itself (row 5)

Raw TLS send loop on real utterances: the link moves **125–146 kB/s**, so a 3 s
clip needs 737 ms and a 4 s clip 852 ms of pure upload, with individual 8 kB
blocks stalling up to **369 ms**.

Lossless FLAC in an Ogg container, same utterances, 10 interleaved POSTs each:

| Utterance | WAV | FLAC (% of WAV) | WAV latency (med/p90/max) | FLAC latency (med/p90/max) |
|---|---|---|---|---|
| 2.95 s | 94 508 B | 33 838 B (34 %) | 0.39 / 0.51 / **2.70** s | 0.37 / 0.38 / **0.39** s |
| 3.70 s | 118 316 B | 46 630 B (37 %) | 0.39 / 0.57 / 0.69 s | 0.38 / 0.39 / 0.44 s |

* Round trip verified **bit-exact** against the source PCM16 (`array_equal`).
* Encode cost **6–10 ms** per utterance on this machine.
* Opus was rejected before shipping: at 24 kbps mean word agreement with the WAV
  transcript was 0.81 and at 48 kbps 0.77, and one Hindi command came back in
  Telugu script. A codec that changes words is not a latency optimisation.

### 4.3 Why not the WebSocket streaming path

Streaming wins *when audio can be sent while the user is still talking*, and
loses when the utterance is already buffered:

| Path | End-of-speech → final transcript |
|---|---|
| REST (paced baseline) | med 1.10–1.36 s, p90 1.55–3.32 s, max 3.60 s |
| WebSocket, frames streamed at real time during speech | med **0.39–0.47 s**, p90 0.41–0.81 s |
| WebSocket, whole buffered utterance on a pre-opened socket, 512-smp burst | med 2.73 s |
| WebSocket, same but 4096-smp chunks | med 2.77 s |
| WebSocket, same but paced at 1× real time (measured from t0) | 5.99 s (= 3.7 s speech + ~2.3 s) |
| WebSocket, socket opened inside the call | med 5.04 s |

The reason the buffered cases are slow is throughput on the socket path, measured
at ~24 kB/s here, versus ~125 kB/s on the REST body path.

Production cannot take the 0.47 s number today because the local gates — speaker
verification and the playback-bleed coherence check — run on the *whole*
utterance and must pass **before** any audio is uploaded. Sending frames at
wake time would upload speech that is about to be rejected. So the live path
stays REST, and `DeepgramStreamSession` remains non-live and documented as such.
This is a privacy decision, and it is the honest reason the streaming gain is
not shipped.

---

## 5. Hidden startup costs (rows 7 and 8)

| Cost | Where it was paid | Fix | Measured |
|---|---|---|---|
| fastembed/ONNX first load **1.84 s** | inside `llm._build_messages`, i.e. inside the first turn | `_warm_embedder()` on a worker thread at startup | warm cost **0.02 s** |
| TCP 340–460 ms + TLS 380–490 ms (~900 ms) | first turn after any idle gap; STT had no keep-alive (only the LLM router did) | `STTRouter.ping()` + `start_keepalive_ping(30 s)` | socket survives >80 s idle |

---

## 6. TTS first audio (row 9)

Streaming the MP3 decode instead of waiting for the whole file:

| Run | Before | After |
|---|---|---|
| 1 | 1.67 s | 1.29 s |
| 2 | 1.75 s | 0.90 s |
| 3 | 1.49 s | 1.11 s |

Audio integrity check after the change: **0.000 s** difference, so the streamed
playback is the same audio. Deepgram Aura was measured slower (1.6–2.6 s first
audio) and stays unselected.

---

## 7. Checks run

| Check | Result |
|---|---|
| `pytest tests` | **303 passed** |
| `tools/check_undefined_names.py` | 0 findings / 59 files |
| `main.py --selftest` | **10/10 PASS**, Layer 5 = *offline Whisper `base.en` (no key, no cloud)* |
| `tools/audit_secret_egress.py` | 0 plaintext secret hits, 512 `enc:` values, 0 failures |

The new counter is visible in the metrics table and the snapshot:

```
stt_lang_repair(1h)
  - deepgram                                  1
{'stt_lang_repair_1h': {'deepgram': 1.0}}
```

New tests:

* `tests/test_phase10_wake_and_latency.py` — measured wake spellings, near-misses,
  hyphen/greeting splitting, phrase-boundary behaviour, single-fire, no-model,
  engine selection, wake source, and a no-cloud-import assertion for the gate.
* `tests/test_phase10_stt_language_and_upload.py` — the measured wrong-language
  transcripts, the `languages`-and-script drift detection, the Hindi/English-only
  allow-list, the configured language, FLAC bit-exactness and size, and a
  never-raise guarantee on bad input.

---

## 8. Not verified / simulated

* **Real microphone wake.** All wake evidence is TTS audio through the real DSP.
* **Live WhatsApp UIA send/call, Meet auto-join, Spotify playback** — still
  simulated/unverifiable without the apps in the required state.
* **MV3 extension bridge and CDP** — port 8765 closed, no 9222/9223 listener, so
  the OCR/keystroke path is what runs.
* **SAPI-voice tests** (`test_phase2_speaker.py`, `test_phase2_quality_gate.py`)
  need voices beyond David/Zira; `test_aec_protocol.py` needs a loopback device.
* **`YOUTUBE_API_KEY` is absent**, so YouTube search is yt-dlp (`ytsearch5`,
  ~1.8 s).
* Latency numbers are this machine's network on the day of measurement; the
  125 kB/s upload and 24 kB/s socket throughput will differ elsewhere. The FLAC
  ratio and the 2.5 s write deadline are the parts that generalise.
