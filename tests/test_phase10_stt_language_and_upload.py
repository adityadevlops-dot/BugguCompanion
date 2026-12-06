"""Phase 10: STT correctness and upload regressions (measured, not assumed).

Two live defects were found by measurement and are pinned here:

  1. Deepgram ``language=multi`` returned *different languages* for Hinglish
     speech: 3-5 of 12 commands came back in Telugu/Gujarati script, and
     "turn up the volume" was transcribed as "turn off the volume" (meaning
     inverted, no foreign script at all).  The response carries its detected
     language in ``alternatives[0].languages``, which makes the failure
     detectable, and ``language=hi`` scored 12/12 on a mixed English+Hinglish
     suite in a single call.
  2. The WAV upload spent 700-850 ms pushing bytes at the measured 125-146 kB/s,
     and occasionally stalled 2.5-3.1 s on the same body.  Lossless FLAC cut the
     body to 34-41 % and removed those stalls.  Opus was rejected: at 24 kbps and
     48 kbps it changed Hindi words and once produced Telugu/Gujarati script.

The tests below use the real encoders but never touch the network.
"""

from __future__ import annotations

import io

import numpy as np
import pytest

from buggu import stt


# ------------------------------------------------------- language-drift signals
@pytest.mark.parametrize(
    "bad_text, expected",
    [
        ("બૂગુ, વોલ્યુમ થોડા કામ કરો.", "gujarati"),
        ("Buggu, దానా బంద్కడ్డు.", "telugu"),
        ("Buggu, కల్ కా రిమైండర్లుగాడు.", "telugu"),
        ("বুগ্গু, ভলিউম কম করো", "bengali"),
        ("பக்கு, ஒலியளவு குறை", "tamil"),
    ],
)
def test_foreign_script_detects_wrong_language(bad_text: str, expected: str) -> None:
    """Transcripts measured while `multi` was in use must be recognised."""
    assert stt._foreign_script(bad_text) == expected


@pytest.mark.parametrize(
    "good_text",
    [
        "Buggu, time क्या हुआ है?",
        "Buggu, open Chrome.",
        "Buggu, WhatsApp पे mummy को message भेजो.",
        "Buggu, Spotify पे लोफी music चलाओ.",
        "",
    ],
)
def test_foreign_script_ignores_hindi_and_english(good_text: str) -> None:
    assert stt._foreign_script(good_text) == ""


@pytest.mark.parametrize(
    "alt, drifted",
    [
        # The exact shape Deepgram returns: languages holds its detection.
        ({"languages": ["gu"], "transcript": "બૂગુ"}, "gu"),
        ({"languages": ["te"], "transcript": "బుగ్గు"}, "te"),
        # Accepted: Hindi and English are the only languages Buggu should hear.
        ({"languages": ["hi"], "transcript": "बुग्गू"}, None),
        ({"languages": ["en"], "transcript": "Buggu"}, None),
        ({"languages": [], "transcript": "Buggu, time क्या हुआ है?"}, None),
        # No `languages` field at all, but the script betrays the decode language:
        # this is the case a languages-only check would miss.
        ({"transcript": "Buggu, వాల్యూమ్ తక్కువ చేయి"}, "telugu"),
        # English reported, foreign script present: still drift.
        ({"languages": ["en"], "transcript": "Buggu, ગાના બંધ"}, "gujarati"),
    ],
)
def test_deepgram_drifted(alt: dict, drifted) -> None:
    assert stt.STTRouter._deepgram_drifted(alt) == drifted


def test_accepted_langs_are_hindi_and_english_only() -> None:
    """Guard the allow-list: adding another language silently disables repair."""
    assert "hi" in stt._ACCEPTED_LANGS
    assert "en" in stt._ACCEPTED_LANGS
    assert not ({"gu", "te", "ta", "bn", "kn", "ml", "pa"} & stt._ACCEPTED_LANGS)


def test_multi_is_no_longer_the_configured_primary() -> None:
    """The measured 3/12 wrong-language rate makes `multi` unfit as the default."""
    router = stt.STTRouter()
    try:
        deepgram = next(p for p in router.providers if p.get("type") == "deepgram")
        assert deepgram["language"] == "hi"
    finally:
        router.close()


# ----------------------------------------------------------------- FLAC upload
def _has_av() -> bool:
    try:
        import av  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


def _decode_ogg(data: bytes) -> np.ndarray:
    import av

    chunks = []
    with av.open(io.BytesIO(data)) as container:
        for frame in container.decode(audio=0):
            chunks.append(frame.to_ndarray().reshape(-1))
    return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.int16)


def _speech_like(seconds: float = 2.0, seed: int = 7) -> np.ndarray:
    """Deterministic speech-shaped signal: word bursts separated by pauses.

    Pure tones with continuous noise do not compress like speech (measured: 78 %
    of WAV), because real speech has near-silent gaps between words.  The same
    TTS utterances production sends measured 34-41 %, so the fixture has to keep
    those pauses or the size assertion tests the wrong thing.
    """
    rng = np.random.default_rng(seed)
    n = int(seconds * stt.SAMPLE_RATE)
    t = np.arange(n) / stt.SAMPLE_RATE
    carrier = 0.5 * np.sin(2 * np.pi * 180 * t) + 0.25 * np.sin(2 * np.pi * 340 * t)
    # 250 ms of speech, 250 ms of pause, repeating.
    gate = (np.arange(n) % (stt.SAMPLE_RATE // 2)) < (stt.SAMPLE_RATE // 4)
    return np.clip(carrier * gate + 0.01 * rng.standard_normal(n), -1.0, 1.0).astype(np.float32)


@pytest.mark.skipif(not _has_av(), reason="PyAV (av) not installed")
def test_flac_is_lossless_and_smaller() -> None:
    audio = _speech_like()
    norm = stt.normalize_audio(audio)
    pcm16 = np.clip(norm * 32767.0, -32768, 32767).astype(np.int16)

    flac = stt.encode_flac(pcm16)
    assert flac, "encode_flac returned nothing; the WAV fallback would be used"
    assert flac[:4] == b"OggS", "expected an Ogg container"

    decoded = _decode_ogg(flac)
    assert decoded.shape == pcm16.shape
    assert np.array_equal(decoded, pcm16), "FLAC must be bit-exact, not merely close"

    wav = stt.pcm_to_wav(audio)
    assert len(flac) < len(wav) * 0.75, (
        f"FLAC {len(flac)}B vs WAV {len(wav)}B: not enough of a win to justify it"
    )


def test_encode_flac_never_raises_on_bad_input() -> None:
    """A compression failure must never break a turn; callers fall back to WAV."""
    stt.encode_flac(np.zeros(0, dtype=np.int16))
    stt.encode_flac(np.zeros(1, dtype=np.int16))
