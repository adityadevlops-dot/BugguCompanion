"""The committed wake fixtures, replayed through the real gate.

Two kinds of test live here:

* **Structural** (fast, always runs): the WAVs exist, are 16 kHz mono, and have
  the expected duration.  A fixture that silently became 8 kHz would still
  "pass" a structural check, so the loader refuses it.
* **Behavioural** (skipped unless the model is present): real Silero + real
  Whisper must fire on the positives and stay quiet on the negatives.  The model
  is not downloaded inside a test, so a clean clone skips these rather than
  making a network call.

These fixtures are **synthetic speech** from Windows SAPI voices, not a recording
of a person.  See ``tools/make_wake_fixtures.py``.
"""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from buggu import config, wake_fixtures
from buggu.wake.whisper_gate import WhisperWakeGate, is_wake_word, transcript_has_wake

FIXTURE_DIR = config.BASE_DIR / "assets" / "wake_fixtures"


# ------------------------------------------------------------------- fixtures
def test_every_declared_fixture_is_committed() -> None:
    missing = wake_fixtures.missing_fixtures(FIXTURE_DIR)
    assert not missing, (
        f"missing {missing}; regenerate with `python tools/make_wake_fixtures.py`"
    )


@pytest.mark.parametrize("name", wake_fixtures.ALL_FIXTURES)
def test_fixture_is_16k_mono_pcm(name: str) -> None:
    with wave.open(str(FIXTURE_DIR / name), "rb") as wf:
        assert wf.getframerate() == 16000, f"{name}: the gate expects 16 kHz"
        assert wf.getnchannels() == 1, f"{name}: the gate expects mono"
        assert wf.getsampwidth() == 2, f"{name}: unexpected sample width"
        seconds = wf.getnframes() / wf.getframerate()
    # Long enough to contain a phrase, short enough to keep the repo small.
    assert 0.8 <= seconds <= 8.0, f"{name}: {seconds:.2f}s is not a usable fixture"


def test_reader_refuses_a_non_16k_file(tmp_path: Path) -> None:
    """The failure mode this guards against is a silent 8 kHz fixture."""
    path = tmp_path / "bad.wav"
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(np.zeros(8000, dtype=np.int16).tobytes())
    with pytest.raises(ValueError, match="16000"):
        wake_fixtures.read_wav(path)


def test_silence_fixture_is_room_tone_not_digital_zeros() -> None:
    """Digital silence would be rejected by the energy floor before decoding.

    That would make the negative test prove nothing about the VAD or the model.
    """
    audio = wake_fixtures.read_wav(FIXTURE_DIR / "negative_silence.wav")
    assert float(np.max(np.abs(audio))) > 0.0, "fixture is pure zeros"
    rms = float(np.sqrt(np.mean(audio**2)))
    assert rms < 0.02, f"room tone is too loud to be 'silence' (rms={rms:.3f})"


# -------------------------------------------------------------------- gate unit
def test_replay_without_a_model_reports_no_fire(tmp_path: Path) -> None:
    """A gate that failed to load must report "did not fire", never crash a run."""
    audio = wake_fixtures.read_wav(FIXTURE_DIR / "positive_hey_buggu.wav")
    # A real instance whose model load failed: this is what a missing model looks
    # like in production, and the replay path must survive it.
    gate = WhisperWakeGate(model_name="__definitely_not_a_model__", vad=None)
    assert not gate.available
    fired, info = wake_fixtures.replay_fixture(gate, audio)
    assert fired is False
    assert info["decodes"] == 0


def test_missing_fixture_is_reported_not_raised(tmp_path: Path) -> None:
    gate = WhisperWakeGate(model_name="__definitely_not_a_model__", vad=None)
    results = wake_fixtures.run_fixtures(gate, tmp_path, only=("positive_hey_buggu.wav",))
    assert len(results) == 1
    assert results[0].error == "missing_fixture"
    assert not results[0].ok


def test_summary_counts_positives_and_negatives_separately() -> None:
    ok = wake_fixtures.ReplayResult("p", True, True, 1, 800.0, "Hey Buggo")
    miss = wake_fixtures.ReplayResult("p2", True, False, 1, 800.0, "nope")
    good_neg = wake_fixtures.ReplayResult("n", False, False, 1, 800.0, "google")
    bad_neg = wake_fixtures.ReplayResult("n2", False, True, 1, 800.0, "Hey Buggo")
    summary = wake_fixtures.summarise([ok, miss, good_neg, bad_neg])
    assert summary == "positives 1/2, negatives 1/2"


# --------------------------------------------------------------- matcher shape
@pytest.mark.parametrize(
    "transcript",
    ["Hey Buggo, are you there?", "Bugga Paws car", "Hey, bugoo", "Bagu"],
)
def test_real_whisper_outputs_for_the_fixtures_are_wakes(transcript: str) -> None:
    """These are the exact transcripts measured for the committed fixtures."""
    assert transcript_has_wake(transcript)


@pytest.mark.parametrize("word", ["bug", "bag", "google", "book", "burger"])
def test_near_misses_stay_rejected(word: str) -> None:
    assert not is_wake_word(word)


# --------------------------------------------------------------- real decode
def _model_available() -> bool:
    try:
        from faster_whisper.utils import download_model

        download_model(config.WAKE_WHISPER_MODEL, local_files_only=True)
        return True
    except Exception:  # noqa: BLE001 - absent model is a normal answer
        return False


@pytest.mark.skipif(
    not _model_available(), reason="offline Whisper model not downloaded on this machine"
)
def test_real_gate_fires_on_positives_and_not_on_negatives() -> None:
    """The actual contract of self-test layer 5, at one test per fixture."""
    from buggu import dsp

    gate = WhisperWakeGate(
        model_name=config.WAKE_WHISPER_MODEL,
        vad=dsp.SileroVADv5(str(config.SILERO_VAD_PATH)),
        silence_end_sec=config.WAKE_WHISPER_SILENCE_END_SEC,
        cpu_threads=config.WAKE_WHISPER_CPU_THREADS,
    )
    assert gate.available, gate.error
    try:
        results = wake_fixtures.run_fixtures(gate, FIXTURE_DIR)
    finally:
        gate.close()

    wrong = [r for r in results if not r.ok]
    assert not wrong, wake_fixtures.detail(
        results, f"whisper:{gate.model_name}", "test"
    )
    # And the positives must actually have been decoded, not fired by accident.
    for result in results:
        if result.expected_wake:
            assert result.decodes >= 1, f"{result.name} fired without a decode"
        else:
            assert not result.fired, f"{result.name} false-fired on {result.transcript!r}"


def test_gate_stats_shape_is_stable() -> None:
    """``--metrics`` and the startup notice read these keys; keep them."""
    import threading

    gate = WhisperWakeGate.__new__(WhisperWakeGate)
    gate._model = None
    gate._lock = threading.Lock()
    gate._decode_ms = []
    gate._decodes = 0
    gate._skipped_silent = 0
    gate._segments_submitted = 0
    gate._segments_dropped = 0
    gate._decode_cpu_ms = 0.0
    gate._decode_wall_ms = 0.0
    gate._cpu_threads = 2
    gate._last_transcript = ""

    stats = gate.stats
    for key in (
        "decodes",
        "segments_submitted",
        "segments_dropped",
        "avg_decode_ms",
        "decode_cpu_pct",
        "cpu_threads",
        "last_transcript",
    ):
        assert key in stats, key
    assert stats["cpu_threads"] == 2.0
