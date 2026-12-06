"""Phase 2: degenerate audio must never become a voiceprint or pass the gate.

The defect these tests lock down was found live: the first enrolment came from
an AEC echo-cancelled clip (~noise), which the embedding model happily turned
into a 256-d vector.  That noise "voiceprint" then accepted *other* noise at
0.63-0.87 similarity — above the 0.62 threshold — while rejecting the real
owner's voice at 0.09.  A silent clip could therefore talk to the assistant.

The fix is a speech-likeness gate (Silero VAD) in front of the embedder:
measured 0.74-0.89 speech frames on real speech, 0.00 on noise/silence/echo.
"""

from __future__ import annotations

import numpy as np
import pytest

from buggu import speaker_verify
from buggu.config import SPEAKER_MIN_SPEECH_RATIO
from buggu.speaker_embed import SpeakerEmbedder, cosine_similarity
from tests.test_phase2_speaker import _load_wav, _sapi_available, _synthesize

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def embedder() -> SpeakerEmbedder:
    e = SpeakerEmbedder()
    if not e._ensure_session():
        pytest.skip(f"embedder unavailable: {e.error}")
    return e


@pytest.fixture(scope="module")
def speech(tmp_path_factory) -> np.ndarray:
    if not _sapi_available():
        pytest.skip("Windows SAPI voices not available")
    d = tmp_path_factory.mktemp("qgate")
    return _load_wav(_synthesize("Microsoft David Desktop", d / "d.wav"))


@pytest.fixture()
def verifier(tmp_path, embedder) -> speaker_verify.OptionalSpeakerVerifier:
    v = speaker_verify.OptionalSpeakerVerifier(
        threshold=0.62,
        embedder=embedder,
        voiceprint_path=tmp_path / "voiceprint.json",
    )
    v.enabled = True
    return v


def _noise(seconds: float, amp: float = 0.02, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return (amp * rng.standard_normal(int(16000 * seconds))).astype(np.float32)


def test_silence_is_never_enrolled(verifier) -> None:
    assert verifier.enroll(np.zeros(16000 * 4, dtype=np.float32)) is False
    assert verifier.is_enrolled is False


def test_noise_is_never_enrolled(verifier) -> None:
    assert verifier.enroll(_noise(4.0)) is False
    assert verifier.is_enrolled is False


def test_real_speech_is_still_enrollable(verifier, speech) -> None:
    """The guard must not block the legitimate path."""
    assert verifier.enroll(speech) is True
    assert verifier.is_enrolled is True
    assert verifier.is_enrolled_user(speech) is True
    assert verifier.last_reason == "scored"
    assert verifier.last_score is not None and verifier.last_score >= 0.62


def test_noise_cannot_pass_verification(verifier, speech, tmp_path) -> None:
    """The live defect: a noise print accepted other noise. Must be impossible now."""
    v = speaker_verify.OptionalSpeakerVerifier(
        threshold=0.62, embedder=verifier._embedder, voiceprint_path=tmp_path / "n.json"
    )
    v.enabled = True
    v._enrolled = verifier._embed(_noise(4.0, seed=11))
    assert v.is_enrolled is True

    # Precondition: noise clips genuinely correlate above threshold. This is why
    # silencing the score alone was not enough — the audio must be rejected.
    raw = cosine_similarity(v._enrolled, v._embed(_noise(4.0, seed=12)))
    assert raw > 0.62, f"precondition: noise clips must correlate, got {raw:.2f}"

    assert v.score(_noise(4.0, seed=13)) is None
    assert v.last_reason == "not_speech"
    assert v.last_score is None


def test_silence_produces_no_score(verifier, speech) -> None:
    verifier.enroll(speech)
    assert verifier.score(np.zeros(16000 * 4, dtype=np.float32)) is None
    assert verifier.last_reason == "not_speech"


def test_non_speech_is_rejected_not_failed_open(verifier, speech) -> None:
    """Regression: 'no score' must not mean 'accept' when there is no speech.

    Sound-alike clips (silence/noise/echo) must be rejected.  Only audio that
    *is* speech but could not be judged may fail open.
    """
    verifier.enroll(speech)
    assert verifier.is_enrolled_user(np.zeros(16000 * 4, dtype=np.float32)) is False
    assert verifier.last_reason == "not_speech"
    assert verifier.is_enrolled_user(_noise(4.0, seed=31)) is False


def test_too_short_speech_still_fails_open(verifier, speech) -> None:
    """A brief real utterance must never lock the owner out."""
    verifier.enroll(speech)
    short = speech[: int(0.4 * 16000)]
    assert verifier.is_enrolled_user(short) is True
    assert verifier.last_reason == "too_short"


def test_speech_quality_separates_speech_from_noise(verifier, speech) -> None:
    q = verifier._quality
    speech_ratio = q.speech_ratio(speech)
    noise_ratio = q.speech_ratio(_noise(4.0))
    assert speech_ratio is not None and noise_ratio is not None
    assert speech_ratio >= SPEAKER_MIN_SPEECH_RATIO
    assert noise_ratio < SPEAKER_MIN_SPEECH_RATIO


def test_replace_requires_longer_audio_than_first_enrollment(verifier) -> None:
    assert speaker_verify.MIN_REPLACE_SEC > speaker_verify.MIN_ENROLL_SEC


def test_speech_quality_fails_open_without_model(tmp_path) -> None:
    from buggu.speech_quality import SpeechQuality

    q = SpeechQuality(model_path=tmp_path / "missing.onnx")
    assert q.is_speech(_noise(2.0), 0.08) is True
