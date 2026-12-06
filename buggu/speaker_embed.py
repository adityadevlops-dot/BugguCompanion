"""WeSpeaker speaker-embedding front end (Kaldi-compatible fbank + ONNX inference).

The previous verifier compared 32 log-magnitude FFT bands with a cosine
similarity.  That measures *spectral shape* (loudness/EQ), not *voice identity*:
two different people speaking into the same microphone score high, and the same
person at a different distance scores low.

This module runs a real speaker-embedding network (WeSpeaker ResNet34, trained on
VoxCeleb2, 256-d embeddings) locally on the CPU.  Nothing leaves the machine.

Privacy notes:
* No audio is ever written to disk here.
* Only the 256-float embedding is persisted, and it is encrypted by the caller
  (see ``speaker_verify``), not stored as a raw array.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional

import numpy as np

from .config import DATA_DIR, SAMPLE_RATE
from .events import LOG

DEFAULT_MODEL_PATH = DATA_DIR / "models" / "wespeaker_resnet34.onnx"

# Kaldi fbank parameters used by WeSpeaker's training recipe.
FRAME_LENGTH_MS = 25.0
FRAME_SHIFT_MS = 10.0
NUM_MEL_BINS = 80
LOW_FREQ = 20.0
PREEMPHASIS = 0.97
FFT_SIZE = 512
EMBED_DIM = 256


# --------------------------------------------------------------------- fbank
def _hz_to_mel(freq: np.ndarray | float) -> np.ndarray:
    return 1127.0 * np.log(1.0 + np.asarray(freq, dtype=np.float64) / 700.0)


def _mel_to_hz(mel: np.ndarray | float) -> np.ndarray:
    return 700.0 * (np.exp(np.asarray(mel, dtype=np.float64) / 1127.0) - 1.0)


def _mel_filterbank(
    num_bins: int = NUM_MEL_BINS,
    fft_size: int = FFT_SIZE,
    sample_rate: int = SAMPLE_RATE,
    low_freq: float = LOW_FREQ,
    high_freq: float = 0.0,
) -> np.ndarray:
    """Triangular mel filters, laid out like Kaldi's ``MelBanks``."""
    if high_freq <= 0.0:
        high_freq = sample_rate / 2.0 + high_freq  # 0 -> Nyquist
    num_fft_bins = fft_size // 2
    fft_bin_width = sample_rate / fft_size

    mel_low = _hz_to_mel(low_freq)
    mel_high = _hz_to_mel(high_freq)
    mel_points = np.linspace(mel_low, mel_high, num_bins + 2)
    hz_points = _mel_to_hz(mel_points)

    bins = np.floor((fft_size + 1) * hz_points / sample_rate).astype(int)
    bins = np.clip(bins, 0, num_fft_bins)

    fb = np.zeros((num_bins, num_fft_bins), dtype=np.float32)
    for i in range(num_bins):
        left, center, right = bins[i], bins[i + 1], bins[i + 2]
        if center == left:
            center += 1
        if right == center:
            right += 1
        for j in range(left, min(center, num_fft_bins)):
            fb[i, j] = (j - left) / max(center - left, 1)
        for j in range(center, min(right, num_fft_bins)):
            fb[i, j] = (right - j) / max(right - center, 1)
    # Kaldi scales by 1 / fft_bin_width for energy consistency.
    return fb


_MEL_FB: Optional[np.ndarray] = None


def _get_mel_fb() -> np.ndarray:
    global _MEL_FB
    if _MEL_FB is None:
        _MEL_FB = _mel_filterbank()
    return _MEL_FB


def compute_fbank(
    audio_16k: np.ndarray,
    sample_rate: int = SAMPLE_RATE,
    num_mel_bins: int = NUM_MEL_BINS,
) -> np.ndarray:
    """Kaldi-style log-mel filterbank features, shape ``(frames, num_mel_bins)``.

    Mirrors ``torchaudio.compliance.kaldi.fbank`` defaults that WeSpeaker trains
    with: 25 ms frames / 10 ms shift, POvey window, pre-emphasis 0.97, DC
    removal, ``snip_edges=True``, 20 Hz..Nyquist mel range, log energies.
    """
    audio = np.asarray(audio_16k, dtype=np.float64).reshape(-1)
    if audio.size == 0:
        return np.zeros((0, num_mel_bins), dtype=np.float32)

    frame_len = int(round(sample_rate * FRAME_LENGTH_MS / 1000.0))
    frame_shift = int(round(sample_rate * FRAME_SHIFT_MS / 1000.0))

    if audio.size < frame_len:
        return np.zeros((0, num_mel_bins), dtype=np.float32)

    num_frames = 1 + (audio.size - frame_len) // frame_shift
    if num_frames <= 0:
        return np.zeros((0, num_mel_bins), dtype=np.float32)

    idx = (
        np.arange(frame_len)[None, :]
        + frame_shift * np.arange(num_frames)[:, None]
    )
    frames = audio[idx]  # (T, frame_len)

    # DC removal, then per-frame pre-emphasis (first sample kept, as Kaldi does).
    frames = frames - frames.mean(axis=1, keepdims=True)
    pre = frames.copy()
    pre[:, 1:] = frames[:, 1:] - PREEMPHASIS * frames[:, :-1]
    frames = pre

    # POvey window (Kaldi default).
    n = np.arange(frame_len, dtype=np.float64)
    povey = (0.5 - 0.5 * np.cos(2.0 * np.pi * n / (frame_len - 1))) ** 0.85
    frames = frames * povey[None, :]

    # Zero-pad to a power of two and take the power spectrum.
    pad = FFT_SIZE - frame_len
    if pad > 0:
        frames = np.pad(frames, ((0, 0), (0, pad)))
    spectrum = np.fft.rfft(frames, n=FFT_SIZE, axis=1)
    power = (spectrum.real ** 2 + spectrum.imag ** 2)[:, : FFT_SIZE // 2]

    fb = _get_mel_fb() if num_mel_bins == NUM_MEL_BINS else _mel_filterbank(num_bins=num_mel_bins)
    mel = power @ fb.T
    mel = np.maximum(mel, np.finfo(np.float32).eps)
    return np.log(mel).astype(np.float32)


# ----------------------------------------------------------------- embedding
class SpeakerEmbedder:
    """Lazy, thread-safe wrapper around the WeSpeaker ONNX model."""

    def __init__(self, model_path: str | Path = DEFAULT_MODEL_PATH) -> None:
        self.model_path = Path(model_path)
        self.error = ""
        self._session = None
        self._lock = threading.Lock()
        self._input_name = ""
        self._output_name = ""

    @property
    def available(self) -> bool:
        return self._session is not None

    def _ensure_session(self) -> bool:
        if self._session is not None:
            return True
        if not self.model_path.exists():
            self.error = "missing_model"
            LOG.warning(
                "Speaker embedder: model missing at %s; speaker verification unavailable.",
                self.model_path,
            )
            return False
        try:
            import onnxruntime as ort

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 1
            opts.inter_op_num_threads = 1
            self._session = ort.InferenceSession(
                str(self.model_path),
                sess_options=opts,
                providers=["CPUExecutionProvider"],
            )
            self._input_name = self._session.get_inputs()[0].name
            self._output_name = self._session.get_outputs()[0].name
            LOG.info("Speaker embedder ready (WeSpeaker ResNet34, 256-d, CPU).")
            return True
        except Exception as exc:  # noqa: BLE001 - never crash startup
            self.error = f"init_error:{type(exc).__name__}"
            LOG.warning(f"Speaker embedder init failed ({exc}); verification unavailable.")
            return False

    def embed(self, audio_16k: np.ndarray) -> Optional[np.ndarray]:
        """Return an L2-normalised 256-d embedding, or None when unavailable."""
        if not self._ensure_session():
            return None
        feats = compute_fbank(audio_16k)
        if feats.shape[0] < 10:
            return None
        # WeSpeaker applies cepstral mean normalisation per utterance.
        feats = feats - feats.mean(axis=0, keepdims=True)
        batch = feats[None, :, :].astype(np.float32)
        try:
            with self._lock:
                out = self._session.run(
                    [self._output_name], {self._input_name: batch}
                )[0]
        except Exception as exc:  # noqa: BLE001
            LOG.warning(f"Speaker embedding inference failed: {exc}")
            return None
        emb = np.asarray(out, dtype=np.float32).reshape(-1)
        if emb.size != EMBED_DIM:
            LOG.warning(f"Unexpected embedding size {emb.size}, expected {EMBED_DIM}.")
            return None
        norm = float(np.linalg.norm(emb))
        return emb / norm if norm > 1e-6 else None


def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    a = np.asarray(a, dtype=np.float32).reshape(-1)
    b = np.asarray(b, dtype=np.float32).reshape(-1)
    na, nb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
    if na < 1e-6 or nb < 1e-6:
        return 0.0
    return float(np.dot(a / na, b / nb))
