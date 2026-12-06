"""Offline "Buggu" wake gate — local Whisper, no cloud, no key, no keyboard.

Why not Porcupine
-----------------
Picovoice was declined and the AccessKey / ``.ppn`` keyword file are absent, so
the only wake path used to be a global hotkey, which needs a keyboard.

Why not Vosk
------------
Measured on 56 real spoken clips (``docs/PHASE_10_REPORT.md``): Vosk's small
English model never once wrote "Buggu" — it produced "google", "buge you",
"bugger", "pucku", "we'll go".  Its grammar mode collapsed every input to
"hey"/"hi"/"[unk]".  Recall 0/16.

Why Whisper
-----------
faster-whisper ``base.en`` writes the wake word as "Buggo", "Bugu", "BUGU",
"Boogoo", "Bagu", "Baku".  With the shape matcher below it measured:

    recall 15/16 (94%)   false positives 0/40 near-miss words

Real-time behaviour
-------------------
Whisper is ~0.5x realtime here, which is far too slow to run inside the DSP
thread.  Two things make it safe:

* **Silence costs nothing.**  A window is only submitted when it contains
  energy above ``min_rms``; an empty room never calls the model.
* **Decoding happens on a worker thread.**  ``process(frame)`` only buffers and
  returns in microseconds, so VAD, segmentation and barge-in keep their timing.
  ``process`` reports a hit one or more frames after the audio that caused it,
  which is exactly how Porcupine's event lag behaves.

Privacy
-------
Same hard rule as before: this is a *local* detector.  Nothing is sent
anywhere until the orchestrator arms a capture after the keyword fires.
"""

from __future__ import annotations

import queue
import re
import threading
import time
from typing import Any, Optional

import numpy as np

from ..config import FRAME_SAMPLES, SAMPLE_RATE
from ..events import LOG

# Words that share the wake word's sound shape but are ordinary English.  Every
# entry here was measured as a real Whisper output for a near-miss clip.
_BANNED = frozenset({
    "bug", "bugs", "bugger", "buggy", "bugle", "bag", "bags", "back", "beg",
    "big", "book", "books", "burger", "burgers", "boogie", "boogy", "bogus",
    "boggle", "pug", "pugs", "google", "goku", "good", "morning", "hung",
    "feeling", "form", "fog", "fuck", "buck", "bucky", "bunga", "bung",
    "puck", "pucku", "boko", "bengal", "pokemon", "book", "bake", "bike",
    "pack", "pick", "peak", "poke", "park",
})

# Greetings Whisper glues onto the wake word ("hi-boo-goo", "heybuggu").
_GREETING_PREFIXES = ("hey", "hi", "hello", "ok", "okay")


def normalise_words(text: str) -> list[str]:
    """Lowercase, un-hyphenate, strip punctuation, and split pet-name prefixes.

    Whisper writes the wake word attached to a greeting ("Hi-boo-goo",
    "hi buggu"), so a token that starts with a greeting is also emitted without
    it.  Only the greeting is stripped — the wake word itself is never altered.
    """
    joined = re.sub(r"(\w)-(\w)", r"\1\2", text.lower())
    joined = re.sub(r"[^a-z\s']", " ", joined)
    words: list[str] = []
    for w in joined.split():
        w = w.strip("'")
        if not w:
            continue
        words.append(w)
        for prefix in _GREETING_PREFIXES:
            if w.startswith(prefix) and len(w) > len(prefix) + 2:
                words.append(w[len(prefix):])
                break
    return words


def is_wake_word(word: str) -> bool:
    """True when a single recognised token sounds like "Buggu".

    Shape (measured, not invented): leading /b/, a back vowel u/o/a among the
    next three letters, and a /g/ or /k/ among the next three.  That accepts
    buggo, bugu, boogoo, baga, baku, bagu; it rejects bug, bag, big, book,
    burger, google, boogie, pug, fog.
    """
    w = word.lower()
    if len(w) < 4 or len(w) > 6 or w in _BANNED:
        return False
    if w[0] != "b":
        return False
    tail = w[1:4]
    if not any(c in "uoa" for c in tail):
        return False
    return any(c in "gk" for c in tail)


def transcript_has_wake(text: str) -> bool:
    return any(is_wake_word(w) for w in normalise_words(text))


class WhisperWakeGate:
    """Local wake-word detector with the same surface as ``PorcupineGate``.

    ``process(frame)`` is called for every 32 ms DSP frame and never blocks on
    the model.  The worker thread owns the Whisper session.
    """

    def __init__(
        self,
        model_name: str = "base.en",
        vad: Any = None,
        vad_threshold: float = 0.55,
        silence_end_sec: float = 0.55,
        min_peak: float = 0.010,
        sensitivity_awake: float = 0.55,
        sensitivity_sleeping: float = 0.60,
    ) -> None:
        self.error: str = ""
        self._model: Any = None
        self._vad = vad
        self._vad_threshold = float(vad_threshold)
        self._mode = "awake"
        self._sensitivity_awake = float(sensitivity_awake)
        self._sensitivity_sleeping = float(sensitivity_sleeping)
        self._silence_end = int(SAMPLE_RATE * silence_end_sec)
        self._min_peak = float(min_peak)
        self._model_name = model_name

        self._lock = threading.Lock()
        self._buf = np.zeros(0, dtype=np.float32)
        self._in_speech = False
        self._quiet_run = 0
        self._detected = threading.Event()
        self._closed = False
        self._last_fire = 0.0
        self._cooldown_sec = 2.0

        self._lock = threading.Lock()
        self._buf = np.zeros(0, dtype=np.float32)
        self._since_submit = 0
        self._heard_speech = False
        self._quiet_run = 0
        self._detected = threading.Event()
        self._closed = False
        self._last_fire = 0.0
        self._cooldown_sec = 2.0

        self._q: queue.Queue[Optional[np.ndarray]] = queue.Queue(maxsize=1)
        self._thread: Optional[threading.Thread] = None
        self._decode_ms: list[float] = []
        self._decodes = 0
        self._skipped_silent = 0

        try:
            from faster_whisper import WhisperModel

            # int8 on CPU: measured ~0.5x realtime for base.en on this laptop.
            self._model = WhisperModel(
                model_name, device="cpu", compute_type="int8", num_workers=1
            )
            self._thread = threading.Thread(target=self._worker, name="BugguWake", daemon=True)
            self._thread.start()
            LOG.info(
                f"Wake gate: offline Whisper '{model_name}' ready "
                f"(window={self._window / SAMPLE_RATE:.1f}s, hop={self._hop / SAMPLE_RATE:.1f}s, "
                "decoded off the DSP thread, no cloud until wake)."
            )
        except Exception as exc:  # noqa: BLE001 - startup must never fail hard
            self.error = f"init_error:{type(exc).__name__}"
            LOG.error(f"Wake gate: offline Whisper init failed ({exc}).")

    @property
    def available(self) -> bool:
        return self._model is not None

    @property
    def engine_name(self) -> str:
        return "whisper"

    @property
    def mode(self) -> str:
        return self._mode

    def set_mode(self, mode: str) -> None:
        self._mode = "sleeping" if str(mode).lower() == "sleeping" else "awake"

    # ------------------------------------------------------------- statistics
    @property
    def stats(self) -> dict[str, float]:
        with self._lock:
            avg = sum(self._decode_ms) / len(self._decode_ms) if self._decode_ms else 0.0
            return {
                "decodes": float(self._decodes),
                "silent_skips": float(self._skipped_silent),
                "avg_decode_ms": avg,
            }

    # ------------------------------------------------------------------- gate
    def process(self, frame_float32: np.ndarray) -> bool:
        """Buffer one 32 ms frame; return True only when a wake was detected.

        Utterance boundaries come from Silero VAD (the same model the DSP worker
        already runs), not from raw energy: per-frame energy cut "Hey Buggu" in
        half, and sliding fixed windows decoded partial words ("book" became a
        wake once).  Whisper therefore always sees a whole phrase, with
        ``silence_end_sec`` of trailing quiet so the last syllable is complete.
        """
        if self._model is None:
            return False
        if self._detected.is_set():
            self._detected.clear()
            self._last_fire = time.monotonic()
            return True

        frame = np.asarray(frame_float32, dtype=np.float32)
        with self._lock:
            self._buf = np.concatenate([self._buf, frame])
            keep = int(SAMPLE_RATE * 6.0)
            if len(self._buf) > keep:
                self._buf = self._buf[-keep:]

            is_speech = self._frame_is_speech(frame)
            if is_speech:
                self._in_speech = True
                self._quiet_run = 0
                return False
            if not self._in_speech:
                self._skipped_silent += 1
                # Room tone: keep only the pre-roll tail.
                self._buf = self._buf[-int(SAMPLE_RATE * 0.5) :]
                return False

            self._quiet_run += len(frame)
            if self._quiet_run < self._silence_end:
                return False
            window = self._buf.copy()
            self._in_speech = False
            self._quiet_run = 0
            self._buf = np.zeros(0, dtype=np.float32)
        if float(np.max(np.abs(window))) < self._min_peak:
            return False
        self._submit(window)
        return False

    def _frame_is_speech(self, frame: np.ndarray) -> bool:
        """Silero probability, with an energy floor so digital silence is cheap."""
        if float(np.sqrt(np.mean(frame**2))) < 0.004:
            return False
        if self._vad is None:
            return True
        try:
            return float(self._vad.prob(frame)) >= self._vad_threshold
        except Exception:  # noqa: BLE001 - never kill the DSP thread
            return True

    def _submit(self, audio: np.ndarray) -> None:
        try:
            self._q.put_nowait(audio)
        except queue.Full:
            # Replace the stale snapshot: newest audio matters most.
            try:
                self._q.get_nowait()
            except queue.Empty:
                pass
            try:
                self._q.put_nowait(audio)
            except queue.Full:
                pass

    def _worker(self) -> None:
        while not self._closed:
            try:
                audio = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            if audio is None:
                break
            if self._decode(audio):
                self._detected.set()

    def _decode(self, audio: np.ndarray) -> bool:
        t0 = time.perf_counter()
        try:
            segments, _ = self._model.transcribe(
                audio,
                language="en",
                beam_size=1,
                vad_filter=False,
                condition_on_previous_text=False,
            )
            text = " ".join(s.text for s in segments).strip()
        except Exception as exc:  # noqa: BLE001 - never kill the worker
            LOG.warning(f"Wake gate: decode error ({type(exc).__name__}: {exc}).")
            return False
        dt_ms = (time.perf_counter() - t0) * 1000.0
        with self._lock:
            self._decode_ms.append(dt_ms)
            if len(self._decode_ms) > 50:
                self._decode_ms.pop(0)
            self._decodes += 1
        if not text or not transcript_has_wake(text):
            return False
        if time.monotonic() - self._last_fire < self._cooldown_sec:
            return False
        LOG.info(f"Wake gate: heard the wake word in {text!r} ({dt_ms:.0f} ms).")
        return True

    def close(self) -> None:
        self._closed = True
        try:
            self._q.put_nowait(None)
        except queue.Full:
            pass
        self._model = None
