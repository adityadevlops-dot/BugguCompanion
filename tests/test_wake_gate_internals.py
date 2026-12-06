"""WhisperWakeGate internals that the measurement work depended on.

Three bugs were found while measuring, and each gets a test here so it cannot
come back silently:

1. ``__init__`` referenced ``self._window``/``self._hop`` before they existed,
   which was caught by a broad ``except`` and surfaced only as
   ``error="init_error:AttributeError"`` — the gate looked "unavailable" forever.
2. ``_decode`` used ``time.thread_time()``, which misses ctranslate2's worker
   threads: a 800 ms decode reported 16 ms of CPU.
3. A 2 s cooldown plus a stale ``last_transcript`` made back-to-back fixture
   replays attribute one clip's words to another.

Every gate here is a **real instance** whose model is a fake: constructing with
``__new__`` skips attributes that ``stats`` needs, and a test that has to fake
half the object is testing the fake.
"""

from __future__ import annotations

import queue
import threading
import time
from typing import Iterable

import numpy as np

from buggu.wake.whisper_gate import WhisperWakeGate, transcript_has_wake


class _Segment:
    def __init__(self, text: str) -> None:
        self.text = text


class _FakeModel:
    """Stands in for ``WhisperModel``; records what it was asked to decode."""

    def __init__(self, text: str = "", burn: bool = False) -> None:
        self.text = text
        self.burn = burn
        self.calls: list[np.ndarray] = []

    def transcribe(self, audio, **kwargs) -> tuple[Iterable[_Segment], None]:  # noqa: ANN001, ARG002
        self.calls.append(np.asarray(audio))
        if self.burn:
            # Burn CPU on ANOTHER thread, the way ctranslate2 does.
            t = threading.Thread(target=lambda: sum(i * i for i in range(600_000)))
            t.start()
            t.join()
        return iter([_Segment(self.text)] if self.text else []), None


def _gate(text: str = "", burn: bool = False, cooldown: float = 0.0) -> WhisperWakeGate:
    """A constructed gate with a fake model, so every attribute is real."""
    gate = WhisperWakeGate(model_name="__test_model__", vad=None, cpu_threads=0)
    gate._model = _FakeModel(text=text, burn=burn)
    gate._cooldown_sec = cooldown
    gate._last_fire = 0.0
    return gate


# ------------------------------------------------------------- construction
def test_failed_init_reports_an_error_instead_of_raising() -> None:
    gate = WhisperWakeGate(model_name="__definitely_not_a_model__", vad=None)
    assert gate.available is False
    assert gate.error.startswith("init_error:"), gate.error
    # And it must never fire, rather than raising from the DSP thread.
    assert gate.process(np.zeros(512, dtype=np.float32)) is False


def test_construction_does_not_raise_attribute_error() -> None:
    """Regression: the duplicate init block referenced _window/_hop unset."""
    gate = WhisperWakeGate(model_name="__definitely_not_a_model__", vad=None)
    assert "AttributeError" not in gate.error


# ---------------------------------------------------------------- cpu timing
def test_decode_cpu_counts_work_done_on_other_threads() -> None:
    gate = _gate(text="", burn=True)
    assert gate._decode(np.zeros(16000, dtype=np.float32)) is False
    stats = gate.stats
    assert stats["decodes"] == 1
    assert stats["decode_cpu_ms"] > 0
    # thread_time() records ~nothing for another thread's work; process_time()
    # records all of it, so CPU must be a meaningful fraction of wall time.
    assert stats["decode_cpu_ms"] >= 0.5 * stats["decode_wall_ms"]


# ------------------------------------------------------------------- cooldown
def test_second_detection_inside_the_cooldown_is_suppressed() -> None:
    gate = _gate(text="Hey Buggo", cooldown=30.0)
    assert gate._decode(np.zeros(16000, dtype=np.float32)) is True
    assert gate._decode(np.zeros(16000, dtype=np.float32)) is False, "cooldown must hold"


def test_detection_after_the_cooldown_fires_again() -> None:
    gate = _gate(text="Hey Buggo", cooldown=0.01)
    assert gate._decode(np.zeros(16000, dtype=np.float32)) is True
    time.sleep(0.05)
    assert gate._decode(np.zeros(16000, dtype=np.float32)) is True


def test_reset_stats_clears_counters_cooldown_and_transcript() -> None:
    gate = _gate(text="Hey Buggo")
    gate._decode(np.zeros(16000, dtype=np.float32))
    assert gate.stats["last_transcript"] == "Hey Buggo"
    gate.reset_stats()
    assert gate.stats["decodes"] == 0
    assert gate.stats["segments_submitted"] == 0
    assert gate.stats["last_transcript"] == ""
    assert gate._last_fire == 0.0


# -------------------------------------------------------------- queue compat
def test_worker_accepts_a_bare_ndarray_on_the_queue() -> None:
    """Older callers/tests put audio directly on the queue.

    The tuple change (audio, submit_ts) must not break them.
    """
    gate = _gate()
    gate._q = queue.Queue(maxsize=4)
    seen: list[np.ndarray] = []

    def _fake_decode(audio: np.ndarray) -> bool:
        seen.append(audio)
        return False

    gate._decode = _fake_decode  # type: ignore[method-assign]

    gate._q.put(np.ones(8, dtype=np.float32))
    gate._q.put(None)
    worker = threading.Thread(target=gate._worker)
    worker.start()
    worker.join(timeout=5.0)
    assert not worker.is_alive()
    assert len(seen) == 1
    assert np.allclose(seen[0], 1.0)


def test_submit_records_the_segment_and_the_timestamp() -> None:
    gate = _gate()
    gate._q = queue.Queue(maxsize=1)
    gate._submit(np.zeros(16000, dtype=np.float32))
    assert gate.stats["segments_submitted"] == 1
    assert gate._last_submit_ts > 0
    audio, submit_ts = gate._q.get_nowait()
    assert audio.shape == (16000,)
    assert submit_ts == gate._last_submit_ts


def test_a_full_queue_replaces_the_stale_item_and_counts_one_segment() -> None:
    gate = _gate()
    gate._q = queue.Queue(maxsize=1)
    gate._submit(np.zeros(100, dtype=np.float32))
    gate._submit(np.ones(200, dtype=np.float32))
    assert gate.stats["segments_submitted"] == 2, "both submissions are segments"
    audio, _ = gate._q.get_nowait()
    assert audio.shape == (200,), "the newest audio must win"


def test_last_speech_ts_marks_when_the_user_stopped() -> None:
    class _SpeechVad:
        def prob(self, frame: np.ndarray) -> float:
            return 0.99 if float(np.max(np.abs(frame))) > 0.05 else 0.0

    gate = WhisperWakeGate(model_name="__test_model__", vad=None, cpu_threads=0)
    gate._model = _FakeModel(text="")
    gate._vad = _SpeechVad()
    gate._vad_threshold = 0.55

    before = time.monotonic()
    gate.process(np.full(512, 0.5, dtype=np.float32))
    assert gate.last_speech_ts >= before, "a speech frame must stamp the clock"
    stamp = gate.last_speech_ts
    gate.process(np.zeros(512, dtype=np.float32))
    assert gate.last_speech_ts == stamp, "silence must not move the speech stamp"


# ------------------------------------------------------------- matcher guards
def test_matcher_is_not_fooled_by_ordinary_english() -> None:
    for phrase in (
        "Can you play some music?",
        "Good morning, how are you?",
        "I read a book yesterday.",
    ):
        assert not transcript_has_wake(phrase), phrase


def test_matcher_accepts_the_measured_spellings() -> None:
    for phrase in ("Hey Buggo", "Buggu pause kar", "Bugu", "Boogoo"):
        assert transcript_has_wake(phrase), phrase
