# Decisions

Short records of choices that were made **because of a measurement**, so that a
future reader does not re-litigate them from memory. Numbers come from
`docs/PHASE_*_REPORT.md`; this file only explains the reasoning.

---

## 1. Vosk is not the wake word engine (0/16 recall)

Phase 10 tested four local wake engines against the same 16 real utterances
("Buggu", "hey Buggu", "buggu sun", …) and a 40-utterance negative set:

| Engine | Recall | False positives |
|---|---|---|
| Vosk small-en (`vosk-model-small-en-us-0.15`) | **0/16** | 0/40 |
| sherpa-onnx KWS (zipformer) | 3–4/16 | 0/40 |
| Porcupine (needs a Picovoice key + `.ppn`) | works, but paid key + per-platform model | — |
| Offline Whisper `base.en` via Silero-gated segments | **15/16** | 0/40 |

Vosk failed for a structural reason, not a tuning reason. Its recogniser returns
`"google"`, `"bug you"`, `"bugger"` for the word "Buggu" — a word that is simply
not in its vocabulary — so no confidence threshold or grammar tweak could rescue
it. Forcing grammar mode made it worse: output collapsed to `hey` / `hi` /
`[unk]`, which then fired on ordinary Hindi conversation. sherpa-onnx KWS did
better than Vosk but still missed plain "Buggu" four times out of five, which is
not a wake word, it is a lottery.

Offline Whisper won because it *transcribes a phrase* instead of classifying an
acoustic pattern, and "Buggu" appears in the transcript as text — which the
existing `is_wake_word` regex could then accept or reject. Latency stayed inside
budget because Silero decides the segment boundaries, so Whisper only ever runs
on ~1.5 s of actual speech rather than on a continuous stream.

Consequences, now permanent:

* `buggu/wake/vosk_gate.py` (class `VoskGate`) was deleted — nothing imported
  it, and keeping a second gate that silently never matched is a trap.
* `vosk` was dropped from `requirements.txt`.
* `sherpa_onnx` was dropped as well, along with the model tree in
  `data/models/kws/` (15 files, 20.1 MB). Nothing loaded it.
* `data/models/vosk/` (70.9 MB) is also unused by any code path; it is left on
  disk only because deleting 70 MB of data is the owner's call, not a refactor
  side effect. It can go whenever.

The live engine is `buggu/wake/whisper_gate.py` (`WhisperWakeGate`,
`is_wake_word`), with Porcupine still preferred *if* a Picovoice key and a
`hey_buggu_windows.ppn` happen to exist. Both are local; neither sends audio
anywhere.

---

## 2. One baseline commit instead of eleven reconstructed ones

The eleven phase reports describe work done before a repository existed at the
project root. The files on disk only ever held their final state, so there is no
per-phase history to recover. Splitting one snapshot into eleven commits would
mean fabricating diffs that never existed, which is worse than an honest
baseline. See `docs/GIT_CLEANUP.md`.

---

## 3. Requirements are split, not pinned

`requirements.txt` is runtime-only and uses lower bounds (`>=`) for the major
libraries. `requirements-dev.txt` carries pytest and the extra SAPI voices. The
reason for bounds rather than `pip freeze` pins: the project targets Python 3.13
on Windows, where several binary wheels (mediapipe, onnxruntime, PySide6) are
still moving fast, and a hard pin would make `setup_venv.ps1` fail on a fresh
machine the day a wheel is yanked. `tools/fetch_models.py` gets the opposite
treatment — model bytes *are* pinned, by SHA-256, because a changed weight file
silently changes behaviour instead of failing loudly.

---

## 4. Models are downloaded, never committed

`data/models/*.onnx|.tflite|.task` are gitignored. They total ~39 MB, which is
enough to bloat a repository that is otherwise source-only, and Git LFS is one
more thing to install before the app can run. `tools/fetch_models.py` replaces
them with a verifiable download; `python main.py --selftest` names whichever
model is missing.

---

## 5. Hardcoded absolute paths were removed, capability was not

`config.ALLOWED_FILE_ROOTS` used to contain the literal
`C:\Users\<one person>\.gemini\antigravity\scratch`. It is now
`Path.home() / ".gemini" / "antigravity" / "scratch"`, which resolves to the same
directory on the machine this was developed on and to the equivalent directory
for anyone else. The launcher, the measurement tools and one live test got the
same treatment. Behaviour is identical; only the assumption that the user is
named "adity" is gone.
