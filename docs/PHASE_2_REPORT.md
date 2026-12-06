# Phase 2 — Real speaker verification

Scope: replace the fake 32-band spectral "voiceprint" with a real speaker
embedding, store it safely, and make the gate actually decide who may talk to
Buggu. Phase 2 is only "done" if a **different person is rejected** and the
**owner is accepted** on the real audio path — evidenced, not asserted.

---

## 1. Why the old verifier had to go

The old path compared 32 log-magnitude FFT bands with a cosine similarity. That
measures spectral shape (loudness/EQ), not voice identity. Measured on two real
Windows SAPI voices, on the same sentence:

```
=== OLD 32-band profile (threshold 0.85) ===
same person, diff content: 0.99  <- must be >= 0.85 to accept
different person         : 0.979 <- must be < 0.85 to reject

=== NEW WeSpeaker embedding ===
same person, diff content: 0.836
different person         : 0.2
```

The old verifier scored a **different person at 0.979** against a 0.85
threshold. It would have let a stranger in, and it was disabled by default, so
it never ran anyway. `tests/test_phase2_speaker.py::test_old_spectral_profile_could_not_separate_speakers`
now locks this in: if someone reintroduces that approach, the test fails.

---

## 2. What replaced it

| Component | File | Detail |
|---|---|---|
| Kaldi-compatible fbank | `buggu/speaker_embed.py` | 80 mel bins, 25 ms / 10 ms, POvey window, pre-emphasis 0.97, FFT 512, 20 Hz–Nyquist, CMN |
| Speaker embedder | `buggu/speaker_embed.py` | WeSpeaker **ResNet34**, VoxCeleb2, 256-d, L2-normalised, ONNX Runtime CPU |
| Model | `data/models/wespeaker_resnet34.onnx` | 26,530,309 bytes, runs fully offline |
| Verifier | `buggu/speaker_verify.py` | encrypted storage, enroll / score / gate |
| Speech-likeness guard | `buggu/speech_quality.py` | Silero VAD v5 fraction-of-speech check |

Input/output contract, read from the model itself:

```
IN  feats ['B', 'T', 80] tensor(float)
OUT embs ['B', 256] tensor(float)
```

Storage is `data/user_voiceprint.json`, holding only an encrypted 256-float
vector (`enc:` Fernet token via `secrets_mgr`, DPAPI-protected key). No audio is
written to disk, and the legacy raw `data/user_voiceprint.npy` is gone.

---

## 3. The defect found during the live check (and fixed)

The first live run exposed two real problems. Both are now fixed and covered by
tests.

### 3a. The stored print was noise, not a voice

The stored vector scored **0.089** against the owner's voice and **0.45–0.49**
against pure noise — it matched noise better than speech. Candidate search:

```
digital silence 7.23s              -> 0.327
noise amp 0.005                    -> 0.452
noise amp 0.02                     -> 0.493
david full                         -> 0.089
david first 7.23s                  -> 0.089
sine 100Hz                         -> 0.327
closest candidate: noise amp 0.02  (0.493)
```

Cause: the enrolling clip was the app's own TTS played through the speakers.
AEC3 cancels that as echo, AGC lifts the residual, and the mic path embeds a
noise-like clip. The clip's crest factor gave it away — live enroll
`peak=0.9882 rms=0.0430` (crest 23.0) and live stranger `peak=0.1820
rms=0.0074` (crest 24.6), versus ~10 for real speech.

The consequence was a security hole, not just a bad print: noise embeds to a
"generic" vector, so noise matches noise.

```
enroll(noise) vs verify(noise 0.001) -> 0.634  PASS
enroll(noise) vs verify(noise 0.005) -> 0.873  PASS
enroll(noise) vs verify(noise 0.02)  -> 0.699  PASS
enroll(noise) vs verify(noise 0.05)  -> 0.663  PASS
```

A silent clip could therefore pass the gate.

### 3b. The stranger turn was accepted *silently*

The gate only logged rejections. In the live log there was no speaker line at
all for the stranger's turn, which made the failure invisible. Every decision is
now logged on both paths, with the reason and score.

### The fix

A speech-likeness gate runs **before** any embedding is trusted. It uses the
Silero VAD model the app already ships. Measured separation:

```
case                            speech frames   ratio   verdict
david (real speech)                   260/341    0.76    speech
zira (real speech)                    262/338    0.78    speech
david 1.2s                              33/37    0.89    speech
david x0.02 (quiet)                   259/341    0.76    speech
david + 0dB noise                     253/341    0.74    speech
white noise 0.02                        0/341    0.00        NO
digital silence                         0/341    0.00        NO
AEC residual (echo cancel)              0/225    0.00        NO
click train crest 23                    0/225    0.00        NO
```

Consequences in code:

* `enroll()` refuses degenerate audio, so noise can never become a voiceprint.
* `score()` returns no score for non-speech, so no meaningless number exists.
* `is_enrolled_user()` **rejects** non-speech but **fails open** for speech it
  could not judge (too short, model unavailable) — a missing check must never
  lock the owner out.
* Re-enrollment uses `replace=True` and needs `MIN_REPLACE_SEC` (2.0 s) instead
  of `MIN_ENROLL_SEC` (1.2 s), so a short misheard turn cannot overwrite a good
  print.
* `BUGGU_ENABLE_AEC3` exists so the mic path can be tested without the app's own
  TTS being echo-cancelled into noise.

This bug was caught by my own fix logging `accepted (reason=not_speech)`, which
is why the fail-open/fail-closed split above is explicit rather than incidental.

---

## 4. Live evidence on the real gate path

Driven through the actual `Orchestrator._run_utterance_turn` speaker section (the
same code the app runs), against the real encrypted voiceprint:

```
after owner turn   -> enrolled=True reason=scored
owner second turn  -> reason=scored score=0.9944503903388977
stranger turn      -> reason=scored score=0.2003215253353119
noise turn         -> reason=not_speech score=None
```

Log as written by the app:

```
turn=0001 | SPEAKER | accepted (reason=scored, score=1.00, threshold=0.62)
turn=0002 | SPEAKER | accepted (reason=scored, score=0.99, threshold=0.62)
turn=0003 | SPEAKER | REJECTED (reason=scored, score=0.20, threshold=0.62)
turn=0004 | SPEAKER | REJECTED (reason=not_speech, no score)
```

Owner accepted at 0.99–1.00, stranger rejected at 0.20, non-speech rejected with
no score.

Persistence across a real restart (new process, print loaded from disk):

```
Speaker embedder ready (WeSpeaker ResNet34, 256-d, CPU).
Speaker verification ENABLED (threshold=0.62, enrolled voiceprint loaded).
```

On-disk form after enrollment:

```
user_voiceprint.json   3704 bytes
{ "version": 2, "embedding": "enc:gAAAAABrE7oGeOAsXsd6 ...
legacy npy: False
```

---

## 5. Robustness of the accepted threshold (0.62)

Enrolled on a full clip, then verified on shorter/noisier versions of the same
voice:

```
  0.8s -> 0.732  pass        1.5s -> 0.803  pass        3.0s -> 0.917  pass
  1.0s -> 0.776  pass        2.0s -> 0.868  pass        5.0s -> 0.961  pass

SNR 20dB -> 0.926  pass      SNR 10dB -> 0.874  pass
SNR  5dB -> 0.802  pass      SNR  0dB -> 0.764  pass

other voice (zira) -> 0.200  reject
```

0.62 leaves clear margin on both sides: real speech never dropped below 0.73,
and a different voice never rose above 0.20.

---

## 6. Correction path (auto-enrolment is a footgun)

Auto-enrolling on the first wake means **whoever speaks first becomes "the
user"**. That is intentional (the app must not lock the owner out on day one) but
it needs an escape hatch. Added:

* tool `enroll_voiceprint` (risk tier `reversible`)
* `Orchestrator.request_reenroll()` arms the next utterance
* the flagged turn enrolls with `replace=True` and speaks a confirmation

Tests: `tests/test_phase2_reenroll.py` (3).

---

## 7. Test results

```
$ .\venv\Scripts\python.exe -m pytest
36 passed, 22 deselected, 25 subtests passed in 10.69s

$ .\venv\Scripts\python.exe -m pytest tests/test_phase2_speaker.py tests/test_phase2_quality_gate.py -m live
20 passed in 16.83s
```

New/changed tests:

| File | Count | Covers |
|---|---|---|
| `tests/test_phase2_speaker.py` | 10 | fbank, embedding contract, speaker separation, old-verifier-was-broken evidence, encrypted storage, short-audio fail-open |
| `tests/test_phase2_quality_gate.py` | 10 | silence/noise never enroll, noise cannot pass, non-speech rejected not failed open, too-short fails open, replace needs longer audio |
| `tests/test_phase2_reenroll.py` | 3 | re-enroll arms, refuses when disabled, consumes the flagged turn without a cloud call |

---

## 8. Definition of done

| Requirement | Status | Evidence |
|---|---|---|
| Real speaker embedding, not spectral shape | **yes** | §1, §5 |
| Runs locally, no audio uploaded for verification | **yes** | ONNX CPU session; `§2` storage is an embedding only |
| Voiceprint encrypted at rest | **yes** | §4 `enc:` token, no `.npy` |
| Owner accepted | **yes** | §4 score 0.99–1.00 |
| Different person rejected | **yes** | §4 score 0.20 vs 0.62 |
| Degenerate audio cannot enroll or pass | **yes** | §3 measured 0.00 speech ratio; tests |
| Every gate decision is logged | **yes** | §4 four lines, accept and reject |
| Survives restart | **yes** | §4 persistence log |
| Owner can correct a bad enrolment | **yes** | §6 |
| No raw audio on disk | **yes** | no audio write path in `speaker_verify`/`speech_quality` |

## 9. Remaining limits (stated, not hidden)

1. Threshold is a fixed global constant. It was validated on two synthetic
   voices plus noise, not on a large real-speaker set; a real user's own
   recordings should be checked before trusting 0.62 on their hardware.
2. The live microphone check could not be done by playing TTS through the
   speakers: the coherence gate correctly rejects speaker playback as
   `coherence_bleed`. The gate path was therefore exercised with real speech
   files through the real orchestrator method (§4). A human speaking into the
   real mic is still the final confirmation.
3. Verification is **opt-in** (`BUGGU_ENABLE_SPEAKER_VERIFY`, default false) so
   a mis-enrolment cannot lock an existing user out of their assistant.
4. Silero VAD is used as a quality guard, not a diarizer; overlapping speakers
   are not separated, so a stranger talking over the owner is not detected.
