"""Speech-likeness gate for audio that is about to be embedded as a voiceprint.

Why this exists
---------------
A speaker-embedding network is a function, not a validity check.  Feed it
near-silence, digital silence, broadband noise, or the residual left behind by
AEC3 echo cancellation, and it returns a confident-looking 256-d vector anyway.
Those degenerate vectors all point in roughly the same direction, so two
*independent* noise clips score ~0.97 against each other and ~0.47 against a
noise "voiceprint" — comfortably above a real-speaker threshold.  Measured on
this machine:

    real speech, speech frames = 0.74 - 0.89
    white noise                = 0.00
    digital silence            = 0.00
    AEC3 echo residual         = 0.00
    click train (crest 23)     = 0.00

So the identity score is only meaningful once the clip is known to contain
speech.  This module answers exactly that question using the Silero VAD model
the app already ships, and nothing more.  It never writes audio anywhere.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional

import numpy as np

from .config import FRAME_SAMPLES, SILERO_VAD_PATH, SILERO_THRESHOLD
from .events import LOG

SPEECH_PROB_THRESHOLD = max(float(SILERO_THRESHOLD), 0.5)


class SpeechQuality:
    """Fraction-of-speech-frames check backed by Silero VAD v5."""

    def __init__(self, model_path: str | Path = SILERO_VAD_PATH) -> None:
        self.model_path = Path(model_path)
        self.error = ""
        self._vad = None
        self._lock = threading.Lock()

    def _ensure(self) -> bool:
        if self._vad is not None:
            return True
        if not self.model_path.exists():
            self.error = "missing_model"
            LOG.warning(
                "Speech-quality check: Silero VAD model missing at %s; "
                "speaker verification will fail open.",
                self.model_path,
            )
            return False
        try:
            from .dsp import SileroVADv5

            self._vad = SileroVADv5(str(self.model_path))
            return True
        except Exception as exc:  # noqa: BLE001 - must never break a turn
            self.error = f"init_error:{type(exc).__name__}"
            LOG.warning(f"Speech-quality check unavailable ({exc}); failing open.")
            return False

    def speech_ratio(self, audio_16k: np.ndarray) -> Optional[float]:
        """Fraction of 32 ms frames classified as speech, or None if unavailable."""
        if not self._ensure():
            return None
        audio = np.asarray(audio_16k, dtype=np.float32).reshape(-1)
        n = (audio.size // FRAME_SAMPLES) * FRAME_SAMPLES
        if n == 0 or self._vad is None:
            return 0.0
        speech = 0
        total = 0
        with self._lock:
            self._vad.reset()
            for i in range(0, n, FRAME_SAMPLES):
                try:
                    prob = self._vad.prob(audio[i : i + FRAME_SAMPLES])
                except Exception as exc:  # noqa: BLE001
                    LOG.warning(f"Speech-quality VAD error ({exc}); failing open.")
                    return None
                total += 1
                if prob >= SPEECH_PROB_THRESHOLD:
                    speech += 1
        return (speech / total) if total else 0.0

    def is_speech(self, audio_16k: np.ndarray, min_ratio: float) -> bool:
        """True when the clip holds enough speech to trust an embedding from it.

        Fails open (returns True) if the VAD is unavailable, so a missing model
        degrades to the previous behaviour instead of locking the user out.
        """
        ratio = self.speech_ratio(audio_16k)
        if ratio is None:
            return True
        if ratio < min_ratio:
            LOG.info(
                "Speech-quality gate: rejected degenerate audio "
                "(speech_ratio=%.2f < %.2f)",
                ratio,
                min_ratio,
            )
            return False
        return True
