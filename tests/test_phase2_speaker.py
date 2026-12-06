"""Phase 2: speaker verification must accept the user and reject other voices.

These tests synthesise two clearly different voices with the Windows SAPI
runtime, so they run on real speech rather than tones.  They are marked ``live``
because they need the SAPI voice runtime and the 25 MB embedding model; the
numeric contract they assert is what Phase 2 is judged on.
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import pytest

from buggu import speaker_embed, speaker_verify
from buggu.speaker_embed import SpeakerEmbedder, compute_fbank, cosine_similarity

pytestmark = pytest.mark.live

TEXT = (
    "Hello, this is a test of the speaker verification system. "
    "I am speaking several sentences so the model has enough audio to work with. "
    "Testing one two three four five."
)


# ------------------------------------------------------------------ utilities
def _sapi_available() -> bool:
    if sys.platform != "win32":
        return False
    try:
        out = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Add-Type -AssemblyName System.Speech; "
                "(New-Object System.Speech.Synthesis.SpeechSynthesizer)."
                "GetInstalledVoices() | ForEach-Object { $_.VoiceInfo.Name }",
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        return "David" in out.stdout and "Zira" in out.stdout
    except Exception:
        return False


def _synthesize(voice: str, path: Path) -> Path:
    cmd = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.SelectVoice('{voice}'); $s.Rate = 0; "
        f"$s.SetOutputToWaveFile('{path}'); $s.Speak('{TEXT}'); $s.Dispose()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", cmd], check=True, timeout=120)
    return path


def _load_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        sr, n, ch = w.getframerate(), w.getnframes(), w.getnchannels()
        raw = w.readframes(n)
    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        audio = audio.reshape(-1, ch).mean(axis=1)
    if sr != 16000:
        idx = np.linspace(0, len(audio) - 1, int(len(audio) * 16000 / sr))
        audio = np.interp(idx, np.arange(len(audio)), audio).astype(np.float32)
    return audio


@pytest.fixture(scope="module")
def voices(tmp_path_factory) -> dict[str, np.ndarray]:
    if not _sapi_available():
        pytest.skip("Windows SAPI voices (David/Zira) not available")
    if not speaker_embed.DEFAULT_MODEL_PATH.exists():
        pytest.skip("WeSpeaker ONNX model not downloaded")
    d = tmp_path_factory.mktemp("voices")
    david = _load_wav(_synthesize("Microsoft David Desktop", d / "david.wav"))
    zira = _load_wav(_synthesize("Microsoft Zira Desktop", d / "zira.wav"))
    return {"same": david, "other": zira}


@pytest.fixture(scope="module")
def embedder() -> SpeakerEmbedder:
    e = SpeakerEmbedder()
    if not e._ensure_session():
        pytest.skip(f"embedder unavailable: {e.error}")
    return e


# --------------------------------------------------------------------- fbank
def test_fbank_shape_and_finiteness() -> None:
    audio = (0.2 * np.sin(2 * np.pi * 150 * np.arange(16000) / 16000)).astype(np.float32)
    feats = compute_fbank(audio)
    assert feats.shape[1] == speaker_embed.NUM_MEL_BINS
    assert feats.shape[0] > 90  # ~1 s at 10 ms shift
    assert np.isfinite(feats).all()


def test_fbank_rejects_too_short_audio() -> None:
    feats = compute_fbank(np.zeros(100, dtype=np.float32))
    assert feats.shape[0] == 0


# --------------------------------------------------------------- embeddings
def test_embedding_is_unit_length(embedder, voices) -> None:
    emb = embedder.embed(voices["same"])
    assert emb is not None
    assert emb.shape == (speaker_embed.EMBED_DIM,)
    assert math.isclose(float(np.linalg.norm(emb)), 1.0, abs_tol=1e-4)


def test_same_speaker_scores_high_and_other_speaker_scores_low(embedder, voices) -> None:
    """The core Phase 2 contract."""
    david = voices["same"]
    zira = voices["other"]
    half = len(david) // 2

    same_emb_1 = embedder.embed(david[:half])
    same_emb_2 = embedder.embed(david[half:])
    other_emb = embedder.embed(zira)

    same_score = cosine_similarity(same_emb_1, same_emb_2)
    other_score = cosine_similarity(same_emb_1, other_emb)

    assert same_score > 0.70, f"same speaker scored too low: {same_score:.3f}"
    assert other_score < 0.45, f"different speaker scored too high: {other_score:.3f}"
    assert same_score - other_score > 0.30, "no usable margin between speakers"


def test_old_spectral_profile_could_not_separate_speakers(voices) -> None:
    """Locks in *why* Phase 2 replaced the old verifier.

    The old 32-band profile scored a different person at ~0.98 against a 0.85
    threshold, i.e. it would have let them in.  Keep this as evidence, and fail
    if someone reintroduces that approach as the gate.
    """
    from buggu.speaker_embed import _mel_filterbank  # noqa: F401  (import sanity)

    def old_embed(a: np.ndarray) -> np.ndarray:
        hop, win = 160, 400
        frames = []
        hann = np.hanning(win)
        for i in range(0, len(a) - win, hop):
            spec = np.abs(np.fft.rfft(a[i : i + win] * hann))
            bands = np.array_split(spec[:128], 32)
            frames.append(np.log1p([float(np.mean(b)) for b in bands]))
        emb = np.mean(frames, axis=0)
        n = np.linalg.norm(emb)
        return emb / n if n > 1e-6 else emb

    score = float(np.dot(old_embed(voices["same"]), old_embed(voices["other"])))
    assert score > 0.85, (
        "If the old profile no longer looks broken, re-derive the Phase 2 "
        f"justification before removing this test (score={score:.3f})"
    )


# -------------------------------------------------------------- verifier API
@pytest.fixture()
def verifier(tmp_path, embedder) -> speaker_verify.OptionalSpeakerVerifier:
    v = speaker_verify.OptionalSpeakerVerifier(
        threshold=0.62,
        embedder=embedder,
        voiceprint_path=tmp_path / "voiceprint.json",
    )
    v.enabled = True  # bypass the config flag for the unit under test
    return v


def test_enroll_then_accept_user_and_reject_stranger(verifier, voices) -> None:
    assert verifier.enroll(voices["same"]) is True
    assert verifier.is_enrolled_user(voices["same"]) is True

    score = verifier.score(voices["other"])
    assert score is not None and score < verifier.threshold
    assert verifier.is_enrolled_user(voices["other"]) is False


def test_voiceprint_is_encrypted_on_disk(verifier, voices, tmp_path) -> None:
    """Only an encrypted embedding may be persisted; never raw audio."""
    verifier.enroll(voices["same"])
    path = tmp_path / "voiceprint.json"
    assert path.exists()

    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw)
    assert "embedding" in data
    assert data["embedding"].startswith("enc:")
    # No float vector should be readable in the clear.
    assert "vec" not in raw
    assert not path.with_suffix(".npy").exists()


def test_enrollment_requires_enough_audio(verifier) -> None:
    assert verifier.enroll(np.zeros(8000, dtype=np.float32)) is False  # 0.5 s


def test_short_audio_never_rejects(verifier, voices) -> None:
    """A clip too short to judge must not lock the user out."""
    verifier.enroll(voices["same"])
    assert verifier.is_enrolled_user(np.zeros(4000, dtype=np.float32)) is True


def test_disabled_verifier_allows_everything() -> None:
    v = speaker_verify.OptionalSpeakerVerifier.__new__(
        speaker_verify.OptionalSpeakerVerifier
    )
    v.enabled = False
    v._enrolled = None
    assert v.is_enrolled_user(np.zeros(16000, dtype=np.float32)) is True
