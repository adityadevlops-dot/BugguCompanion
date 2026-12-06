"""Phase 10: offline "Buggu" wake gate and latency-path regressions.

The matcher tests are derived from **measured** transcripts (faster-whisper
``base.en`` on 56 spoken clips; see ``docs/PHASE_10_REPORT.md``), not from
guesses.  The gate tests inject a fake VAD and a fake decode function, so they
run in milliseconds and never load Whisper or touch the network.
"""

from __future__ import annotations

import numpy as np
import pytest

from buggu import config, dsp
from buggu.wake import whisper_gate
from buggu.wake.whisper_gate import (
    WhisperWakeGate,
    is_wake_word,
    transcript_has_wake,
)

# --------------------------------------------------------------------- matcher
# Every string on the left is a real Whisper output for a spoken "Buggu".
WAKE_SPELLINGS = [
    "Buggu.", "Hey Buggu.", "Buggu, what is the time?", "Hi Buggu.",
    "Buggo", "Hey, Buggo.", "BUGU", "Bugu, what is the time?",
    "Boogoo!", "Hey Boogoo!", "Boogoo, what is the time?", "Hi-boo-goo!",
    "Baku", "Hey, Baku.", "Bagu", "Bugoo.",
]

# Every string on the left is a real Whisper output for a *different* word.
NEAR_MISSES = [
    "Bug.", "Book.", "Burger", "Google.", "Good morning.", "bag", "Boogie.",
    "Pug.", "Big.", "FOG", "Bugger", "Back.", "Goku.", "Bug!",
]


@pytest.mark.parametrize("line", WAKE_SPELLINGS)
def test_measured_wake_spellings_match(line: str) -> None:
    assert transcript_has_wake(line), line


@pytest.mark.parametrize("line", NEAR_MISSES)
def test_measured_near_misses_are_rejected(line: str) -> None:
    assert not transcript_has_wake(line), line


def test_hyphenated_wake_word_is_joined() -> None:
    assert transcript_has_wake("hi-boo-goo")
    assert is_wake_word("boogoo")


def test_empty_and_punctuation_only_text_is_not_a_wake() -> None:
    assert not transcript_has_wake("")
    assert not transcript_has_wake("... ?!")


# ------------------------------------------------------------------------ gate
class _FakeVad:
    """Silero stand-in: speech while the gate is told to hear it."""

    def __init__(self) -> None:
        self.speaking = False

    def prob(self, frame: np.ndarray) -> float:  # noqa: ARG002 - signature parity
        return 0.95 if self.speaking else 0.01


def _gate(monkeypatch, transcript: str = "Buggu.") -> tuple[WhisperWakeGate, _FakeVad, list[float]]:
    vad = _FakeVad()
    gate = WhisperWakeGate(vad=vad, silence_end_sec=0.2)
    # Replace the model with a stub so no 138 MB download happens in tests.
    monkeypatch.setattr(gate, "_model", object(), raising=False)
    decoded: list[float] = []

    def _fake_decode(audio: np.ndarray) -> bool:  # noqa: ARG001 - audio ignored
        decoded.append(len(audio))
        return transcript_has_wake(transcript)

    monkeypatch.setattr(gate, "_decode", _fake_decode, raising=False)
    gate._q = __import__("queue").Queue(maxsize=1)
    return gate, vad, decoded


def _frame(amplitude: float = 0.2) -> np.ndarray:
    t = np.arange(config.FRAME_SAMPLES) / 16000.0
    return (amplitude * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def _silent() -> np.ndarray:
    return np.zeros(config.FRAME_SAMPLES, dtype=np.float32)


def test_gate_fires_after_a_whole_phrase_and_not_before(monkeypatch) -> None:
    gate, vad, decoded = _gate(monkeypatch, "Buggu.")
    monkeypatch.setattr(gate, "_submit", lambda w: decoded.append(float(len(w))), raising=False)

    vad.speaking = True
    for _ in range(12):  # ~0.38 s of speech
        assert gate.process(_frame()) is False
    assert decoded == [], "must not decode a partial phrase"

    vad.speaking = False
    for i in range(10):  # 0.32 s of trailing silence
        fired = gate.process(_silent())
        if i < 5:
            assert fired is False
    assert len(decoded) == 1, "exactly one whole-phrase decode"
    assert decoded[0] >= 0.35 * config.SAMPLE_RATE


def test_gate_ignores_pure_silence_without_decoding(monkeypatch) -> None:
    gate, vad, decoded = _gate(monkeypatch, "Buggu.")
    monkeypatch.setattr(gate, "_submit", lambda w: decoded.append(float(len(w))), raising=False)
    vad.speaking = False
    for _ in range(200):
        assert gate.process(_silent()) is False
    assert decoded == []


def test_gate_reports_a_detection_on_a_later_frame(monkeypatch) -> None:
    gate, vad, _decoded = _gate(monkeypatch, "Hey Buggu.")
    monkeypatch.setattr(gate, "_submit", lambda w: None, raising=False)

    vad.speaking = True
    for _ in range(10):
        gate.process(_frame())
    vad.speaking = False
    for _ in range(20):
        gate.process(_silent())

    # The worker thread is what sets the flag in production; emulate it and
    # assert the next process() call turns it into a single True.
    gate._detected.set()
    results = [gate.process(_silent()) for _ in range(3)]
    assert results[0] is True
    assert results[1:] == [False, False], "a detection must fire exactly once"


def test_gate_without_model_never_fires() -> None:
    gate = WhisperWakeGate.__new__(WhisperWakeGate)
    gate._model = None
    assert gate.process(np.zeros(config.FRAME_SAMPLES, dtype=np.float32)) is False
    assert gate.available is False


# ------------------------------------------------------------------ dsp wiring
def test_wake_engine_selection_defaults_to_a_local_gate(monkeypatch) -> None:
    monkeypatch.setattr(dsp, "WAKE_ENGINE", "whisper")
    monkeypatch.setattr(dsp, "WhisperWakeGate", lambda **kw: ("whisper-gate", kw))
    gate = dsp._build_wake_gate()
    assert gate[0] == "whisper-gate"
    assert "vad" in gate[1], "the gate must receive a VAD for phrase boundaries"


def test_wake_source_is_recorded_from_the_engine(monkeypatch) -> None:
    metrics_sources: list[str] = []
    monkeypatch.setattr(dsp, "record_wake", metrics_sources.append)

    class _Gate:
        available = True
        error = ""
        engine_name = "whisper"

        def process(self, frame: np.ndarray) -> bool:  # noqa: ARG002
            return True

    seg = dsp.Segmenter(vad=_FakeVad(), wake_gate=_Gate(), in_idle=True)
    events = seg.process(_frame())
    assert [e.type for e in events] == [dsp.EventType.WAKE_DETECTED]
    # ``ts`` was added for wake -> earcon latency; the source is what this test
    # is about, and the timestamp must be a real number the orchestrator can use.
    payload = events[0].payload
    assert payload["source"] == "whisper"
    assert isinstance(payload["ts"], float) and payload["ts"] > 0
    assert metrics_sources == ["whisper"]


def test_wake_gate_module_exposes_no_cloud_calls() -> None:
    """A wake gate must not be able to send audio anywhere."""
    source = open(whisper_gate.__file__, encoding="utf-8").read()
    for banned in ("httpx", "requests", "urllib", "socket", "openai", "deepgram"):
        assert banned not in source.lower(), f"wake gate must not reference {banned}"
