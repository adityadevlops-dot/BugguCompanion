"""Speaker verification: is this the enrolled user's voice?

Phase 2 replaced the old 32-band spectral profile, which measured loudness/EQ
rather than identity.  Measured on two different TTS voices, the old verifier
scored a *different person* at 0.979 against a 0.85 threshold — it could not tell
people apart at all.  The new path uses a WeSpeaker ResNet34 speaker-embedding
network (VoxCeleb2) running locally; the same pair scores 0.20.

Storage: only the 256-float embedding is kept, encrypted with the app's existing
DPAPI-protected Fernet key (``secrets_mgr``).  No audio is written to disk.

Everything here is fail-soft: if the model or key is unavailable, verification
reports "not enabled" rather than blocking the user out of their own assistant.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Optional

import numpy as np

from . import secrets_mgr
from .config import (
    DATA_DIR,
    ENABLE_SPEAKER_VERIFY,
    RE_ENROLL_MIN_SEC,
    SAMPLE_RATE,
    SPEAKER_MIN_SPEECH_RATIO,
    SPEAKER_VERIFY_THRESHOLD,
)
from .events import LOG
from .speaker_embed import SpeakerEmbedder, cosine_similarity
from .speech_quality import SpeechQuality

VOICEPRINT_PATH = DATA_DIR / "user_voiceprint.json"

# Minimum audio needed for a trustworthy embedding (~1.2 s at 16 kHz).
MIN_ENROLL_SEC = 1.2
MIN_VERIFY_SEC = 0.8
# Replacing an existing print needs more evidence than creating the first one,
# so a short misheard utterance cannot wipe a good enrollment.
MIN_REPLACE_SEC = max(2.0, float(RE_ENROLL_MIN_SEC))
# Embeddings are averaged over up to this many enrollment samples.
MAX_ENROLL_SAMPLES = 5


def _encrypt_embedding(emb: np.ndarray) -> str:
    payload = json.dumps(
        {"dim": int(emb.size), "vec": [round(float(x), 6) for x in emb]}
    )
    return secrets_mgr.encrypt_col(payload)


def _decrypt_embedding(token: str) -> Optional[np.ndarray]:
    raw = secrets_mgr.decrypt_col(token)
    if not raw:
        return None
    try:
        data = json.loads(raw)
        vec = np.asarray(data["vec"], dtype=np.float32)
        norm = float(np.linalg.norm(vec))
        return vec / norm if norm > 1e-6 else None
    except Exception:  # noqa: BLE001 - corrupt print must not crash startup
        return None


class OptionalSpeakerVerifier:
    """Verifies the speaker against an enrolled voiceprint when enabled."""

    def __init__(
        self,
        threshold: float = SPEAKER_VERIFY_THRESHOLD,
        embedder: Optional[SpeakerEmbedder] = None,
        voiceprint_path: Path = VOICEPRINT_PATH,
        quality: Optional[SpeechQuality] = None,
    ) -> None:
        self.threshold = float(threshold)
        self.enabled = False
        self.error = ""
        self._enrolled: Optional[np.ndarray] = None
        self._samples: list[np.ndarray] = []
        self._embedder = embedder or SpeakerEmbedder()
        self._quality = quality or SpeechQuality()
        self._path = Path(voiceprint_path)
        self._last_score: Optional[float] = None
        self._last_reason = "not_checked"

        if not ENABLE_SPEAKER_VERIFY:
            LOG.info(
                "OptionalSpeakerVerifier is DISABLED by config "
                "(ENABLE_SPEAKER_VERIFY=False)."
            )
            return

        if not self._embedder.available and not self._embedder._ensure_session():
            self.error = self._embedder.error or "embedder_unavailable"
            LOG.warning(
                f"Speaker verification requested but unusable ({self.error}); "
                "turns will not be rejected."
            )
            return

        self.enabled = True
        if self._path.exists():
            try:
                token = json.loads(self._path.read_text(encoding="utf-8"))["embedding"]
            except Exception as exc:  # noqa: BLE001
                LOG.warning(f"Voiceprint file unreadable ({exc}); will re-enroll.")
                token = ""
            self._enrolled = _decrypt_embedding(token) if token else None
            if self._enrolled is not None:
                LOG.info(
                    f"Speaker verification ENABLED (threshold={self.threshold:.2f}, "
                    "enrolled voiceprint loaded)."
                )
            else:
                LOG.warning(
                    "ENABLE_SPEAKER_VERIFY=True but the stored voiceprint could not be "
                    "decrypted; will enroll on the next wake."
                )
        else:
            LOG.warning(
                "ENABLE_SPEAKER_VERIFY=True but no voiceprint enrolled yet; "
                "will enroll on first wake."
            )

    # ------------------------------------------------------------------ setup
    @property
    def is_enrolled(self) -> bool:
        return self._enrolled is not None

    @property
    def last_score(self) -> Optional[float]:
        return self._last_score

    def _embed(self, audio_16k: np.ndarray) -> Optional[np.ndarray]:
        if self._embedder is None:
            return None
        return self._embedder.embed(audio_16k)

    def enroll(
        self,
        audio_16k: np.ndarray,
        persist: bool = True,
        replace: bool = False,
    ) -> bool:
        """Enroll (or add a sample to) the user voiceprint.

        ``replace=True`` discards previous samples and requires a longer clip, so
        an explicit re-enrolment cannot be corrupted by a short misheard turn
        that just happened to arrive first.
        """
        seconds = len(audio_16k) / 16000.0
        need = MIN_REPLACE_SEC if replace else MIN_ENROLL_SEC
        if seconds < need:
            LOG.warning(
                "Enrollment skipped: only %.2fs of audio (need %.1fs).",
                seconds,
                need,
            )
            return False

        # Never learn from audio that is not speech.  Without this, a silent or
        # echo-residual clip becomes a noise "voiceprint" that then accepts
        # other noise (measured: 0.63-0.87 similarity between noise clips).
        if not self._quality.is_speech(audio_16k, SPEAKER_MIN_SPEECH_RATIO):
            LOG.warning(
                "Enrollment rejected: clip does not contain enough speech to "
                "form a voiceprint (%.2fs).", seconds,
            )
            return False

        emb = self._embed(audio_16k)
        if emb is None:
            LOG.warning("Enrollment failed: could not compute an embedding.")
            return False

        if replace:
            self._samples = [emb]
        else:
            self._samples.append(emb)
            if len(self._samples) > MAX_ENROLL_SAMPLES:
                self._samples = self._samples[-MAX_ENROLL_SAMPLES:]

        mean = np.mean(np.stack(self._samples), axis=0).astype(np.float32)
        norm = float(np.linalg.norm(mean))
        self._enrolled = mean / norm if norm > 1e-6 else mean
        if persist:
            self._persist()
        LOG.info(
            "Voiceprint %s from %d sample(s) (%.2fs of audio).",
            "replaced" if replace else "updated",
            len(self._samples),
            seconds,
        )
        return True

    def _persist(self) -> None:
        if self._enrolled is None:
            return
        try:
            token = _encrypt_embedding(self._enrolled)
            self._path.write_text(
                json.dumps({"version": 2, "embedding": token}, indent=2),
                encoding="utf-8",
            )
            LOG.info(f"Encrypted voiceprint saved to {self._path.name}.")
        except Exception as exc:  # noqa: BLE001 - encryption must never break a turn
            LOG.warning(f"Could not persist voiceprint: {exc}")

    # ----------------------------------------------------------- verification
    def score(self, audio_16k: np.ndarray) -> Optional[float]:
        """Cosine similarity to the enrolled voice, or None when unavailable."""
        if not self.enabled or self._enrolled is None:
            self._last_reason = "not_enabled_or_not_enrolled"
            return None
        if len(audio_16k) / SAMPLE_RATE < MIN_VERIFY_SEC:
            # Too short to judge reliably; do not reject on this basis.
            self._last_reason = "too_short"
            return None
        if not self._quality.is_speech(audio_16k, SPEAKER_MIN_SPEECH_RATIO):
            # Degenerate audio embeds to a "generic" vector; any score it
            # produces is meaningless, so refuse to produce one at all.
            self._last_reason = "not_speech"
            self._last_score = None
            return None
        emb = self._embed(audio_16k)
        if emb is None:
            self._last_reason = "embed_failed"
            return None
        self._last_score = cosine_similarity(emb, self._enrolled)
        self._last_reason = "scored"
        return self._last_score

    def is_enrolled_user(self, audio_16k: np.ndarray) -> bool:
        """True when the audio plausibly belongs to the enrolled user.

        Returns True when verification is disabled, not enrolled, or the clip is
        too short — a missing/failed check must never lock the user out.
        """
        self._last_reason = "not_checked"
        if not self.enabled:
            self._last_reason = "disabled"
            return True
        if self._enrolled is None:
            if self.enroll(audio_16k, replace=True):
                self._last_reason = "enrolled_now"
            else:
                self._last_reason = "enroll_failed_allow"
            return True
        s = self.score(audio_16k)
        if s is None:
            # Two very different situations look like "no score":
            #  * the clip is speech but we could not judge it (too short, model
            #    failure) -> fail open, never lock the user out;
            #  * the clip contains no speech at all (silence, noise, echo
            #    residual) -> reject, since a real speaker's clip has speech.
            return self._last_reason not in ("not_speech",)
        return s >= self.threshold

    @property
    def last_reason(self) -> str:
        """Machine-readable outcome of the most recent gate decision."""
        return self._last_reason

    def describe(self) -> str:
        if not self.enabled:
            return "disabled"
        if self._enrolled is None:
            return "enabled (not enrolled)"
        return f"enabled (threshold={self.threshold:.2f})"
