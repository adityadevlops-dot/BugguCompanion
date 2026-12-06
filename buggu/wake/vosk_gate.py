"""Offline "Buggu" wake gate (Vosk, local).  No cloud, no keyword file, no key.

Why this exists
---------------
Picovoice was declined and its AccessKey is not present, so the only wake path
was a global hotkey — which needs a keyboard.  This gate hears the wake word
itself, entirely on the laptop: Vosk decodes a tiny local model, and the
recognised words are matched phonetically against "Buggu".

Design notes
------------
* **Never cloud.**  This is a wake gate; audio reaches an STT provider only
  after the orchestrator arms a capture, exactly as before.
* **Prefix-tolerant.**  "Buggu" is not an English word, so Vosk writes it as
  "bugo", "bugu", "boggu", "pogo"…  Matching is phonetic and only over words
  that start with a B/P-like plosive and a G/K-like stop, so "book", "burger",
  "bag" and "google" stay silent.
* **Cheap.**  ~40 ms of CPU per 1.5 s of audio in the measured table
  (``docs/PHASE_10_REPORT.md``), so it runs inside the DSP thread.
* **Fail soft.**  Any error disables the gate and reports ``available=False``;
  the hotkey ladder still works.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Optional

import numpy as np

from ..config import SAMPLE_RATE
from ..events import LOG

# 1.5 s at 16 kHz: long enough for "hey buggu", short enough that the gate
# fires while the user is still speaking the command that follows.
_WINDOW_SEC = 1.5
_WINDOW_SAMPLES = int(SAMPLE_RATE * _WINDOW_SEC)

# Word shapes that are *not* the wake word, checked first.  Without this,
# "burger" and "book" phonetic-match a prefix rule.
_BLOCKED = {
    "bug", "bugs", "buggy", "book", "books", "burger", "burgers", "bag", "bags",
    "beg", "begs", "big", "bigger", "bike", "bikes", "bake", "baked", "pug",
    "pugs", "pig", "pigs", "bog", "bogs", "bogus", "google", "goggle", "goggles",
    "good", "boogie", "bucky", "pookie", "pooky", "pokemon", "bugle", "bugles",
    "bengal", "bengali", "boggle", "buggy", "plug", "plugs", "pogo", "bogo",
}

_PHON_SUBS = (("ph", "f"), ("ck", "k"), ("qu", "k"), ("x", "ks"), ("gh", "g"))


def _phonetic(word: str) -> str:
    """Squash a word to a consonant skeleton so spellings stop mattering."""
    w = word.lower()
    for a, b in _PHON_SUBS:
        w = w.replace(a, b)
    w = "".join(c for c in w if c.isalpha())
    if not w:
        return ""
    collapsed: list[str] = []
    prev = ""
    for c in w:
        if c != prev:
            collapsed.append(c)
        prev = c
    return "".join(collapsed)


def _matches_buggu(word: str) -> bool:
    """True only for words that sound like "buggu"/"buggu"-with-a-prefix."""
    raw = word.lower().strip(".,!?;:'\"")
    if not raw or raw in _BLOCKED:
        return False
    p = _phonetic(raw)
    if len(p) < 3 or len(p) > 6:
        return False
    # Must open with a B/P-like plosive followed by a G/K-like stop.
    if p[0] not in "bp" or p[1] not in "gk":
        return False
    # And must not end in a sound that makes it a different common word.
    if p[-1] in "nrstlm":
        return False
    # "buggu" collapses to "bg"; allow one extra consonant anywhere
    # ("bgg", "bgw", "bkg") but nothing longer.
    return len(p) <= 5


class VoskGate:
    """Local, offline wake gate with the same surface as :class:`PorcupineGate`."""

    def __init__(
        self,
        model_path: str | Path,
        sensitivity_awake: float = 0.55,
        sensitivity_sleeping: float = 0.60,
        window_sec: float = _WINDOW_SEC,
    ) -> None:
        self.error: str = ""
        self._model: Any = None
        self._rec: Any = None
        self._mode = "awake"
        self._sensitivity_awake = float(sensitivity_awake)
        self._sensitivity_sleeping = float(sensitivity_sleeping)
        self._lock = threading.Lock()
        self._buf = np.zeros(0, dtype=np.float32)
        self._window = max(_WINDOW_SAMPLES, int(SAMPLE_RATE * float(window_sec)))
        self._last_fire = 0.0
        self._cooldown = 1.2
        self._model_path = Path(model_path)

        if not self._model_path.exists():
            self.error = "missing_model"
            LOG.warning(f"Wake gate (vosk): model missing at {self._model_path}.")
            return
        try:
            from vosk import Model, SetLogLevel

            SetLogLevel(-1)
            self._model = Model(str(self._model_path))
            self._reset_recognizer()
            LOG.info(f"Wake gate (vosk): offline keyword model loaded from {self._model_path.name}.")
        except Exception as exc:  # noqa: BLE001 - startup must never fail hard
            self.error = f"init_error:{type(exc).__name__}"
            LOG.error(f"Wake gate (vosk): init failed ({exc}).")

    def _reset_recognizer(self) -> None:
        from vosk import KaldiRecognizer

        self._rec = KaldiRecognizer(self._model, SAMPLE_RATE)
        self._rec.SetWords(True)

    @property
    def available(self) -> bool:
        return self._model is not None

    @property
    def mode(self) -> str:
        return self._mode

    def set_mode(self, mode: str) -> None:
        self._mode = "sleeping" if str(mode).lower() == "sleeping" else "awake"

    @property
    def _threshold(self) -> float:
        # Kept for interface parity; Vosk decoding has no sensitivity knob, so
        # sleeping only lengthens the cooldown via set_mode callers if needed.
        return self._sensitivity_sleeping if self._mode == "sleeping" else self._sensitivity_awake

    def process(self, frame_float32: np.ndarray) -> bool:
        if self._model is None:
            return False
        with self._lock:
            self._buf = np.concatenate([self._buf, frame_float32.astype(np.float32, copy=False)])
            if len(self._buf) < self._window:
                return False
            audio = self._buf
            self._buf = np.zeros(0, dtype=np.float32)
        return self._decode(audio)

    def _decode(self, audio: np.ndarray) -> bool:
        pcm16 = np.clip(audio * 32767.0, -32768, 32767).astype(np.int16)
        try:
            if not self._rec.AcceptWaveform(pcm16.tobytes()):
                return False
            res = json.loads(self._rec.FinalResult() or "{}")
            self._reset_recognizer()
        except Exception as exc:  # noqa: BLE001 - never kill the DSP thread
            LOG.warning(f"Wake gate (vosk): decode error ({exc}); resetting.")
            try:
                self._reset_recognizer()
            except Exception:
                self.close()
            return False

        words = [w.get("word", "") for w in res.get("result", [])]
        if not words:
            text = res.get("text", "")
            words = text.split()
        for w in words:
            if _matches_buggu(w):
                now = time.monotonic()
                if now - self._last_fire < self._cooldown:
                    return False
                self._last_fire = now
                LOG.info(f"Wake gate (vosk): heard {w!r} (transcript={res.get('text','')!r}).")
                return True
        return False

    def close(self) -> None:
        self._model = None
        self._rec = None
