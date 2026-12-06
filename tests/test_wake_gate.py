"""Phase 0 guard: which audio can reach a cloud STT provider, and in what order.

The segmenter is deterministic and takes a fake VAD/wake gate, so these tests
describe the *privacy contract* that later phases tighten (Phase 1 makes
``idle_vad`` impossible in IDLE/SLEEPING).
"""

import numpy as np

from buggu import dsp, metrics
from buggu.drop_reasons import DropReason
from buggu.events import EventType
from buggu.orchestrator import cloud_upload_allowed
from buggu.events import State


class FakeVad:
    def __init__(self, probability: float = 0.95) -> None:
        self.probability = probability
        self.reset_calls = 0

    def prob(self, frame: np.ndarray) -> float:
        return self.probability

    def reset(self) -> None:
        self.reset_calls += 1


class FakeWakeGate:
    """Returns True exactly once, on a chosen frame index."""

    def __init__(self, fire_at: int = 3, available: bool = True) -> None:
        self.fire_at = fire_at
        self.available = available
        self.error = "" if available else "missing_ppn"
        self.calls = 0
        self.modes: list[str] = []
        self.engine_name = "porcupine"

    def set_mode(self, mode: str) -> None:
        self.modes.append(mode)

    def process(self, frame: np.ndarray) -> bool:
        self.calls += 1
        return self.calls == self.fire_at


def _frames(n: int, amplitude: float = 0.2) -> list[np.ndarray]:
    t = np.arange(dsp.FRAME_SAMPLES) / 16000.0
    tone = (amplitude * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    return [tone.copy() for _ in range(n)]


def _silence(n: int) -> list[np.ndarray]:
    return [np.zeros(dsp.FRAME_SAMPLES, dtype=np.float32) for _ in range(n)]


def _utterance_events(events):
    return [e for e in events if e.type == EventType.UTTERANCE_READY]


def test_idle_speech_without_wake_is_blocked_and_counted() -> None:
    metrics.METRICS.reset()
    seg = dsp.Segmenter(vad=FakeVad(), wake_gate=None, in_idle=True)

    produced = []
    for frame in _frames(120):
        produced.extend(seg.process(frame))

    assert _utterance_events(produced) == [], "IDLE audio must never become an utterance"
    assert seg.last_drop_reason == DropReason.IDLE_NO_WAKE
    blocked = metrics.METRICS.snapshot()["precloud_blocked_seconds_1h"]
    assert blocked.get("idle_no_wake", 0) > 0.0
    metrics.METRICS.reset()


def test_sleeping_speech_is_counted_under_sleeping_no_wake() -> None:
    metrics.METRICS.reset()
    seg = dsp.Segmenter(vad=FakeVad(), wake_gate=None, in_idle=False, in_sleeping=True)

    for frame in _frames(60):
        seg.process(frame)

    assert seg.last_drop_reason == DropReason.SLEEPING_NO_WAKE
    blocked = metrics.METRICS.snapshot()["precloud_blocked_by_1h"]
    assert blocked.get("sleeping_no_wake", 0) >= 1
    metrics.METRICS.reset()


def test_wake_event_opens_exactly_one_capture_including_pre_roll() -> None:
    metrics.METRICS.reset()
    gate = FakeWakeGate(fire_at=3)
    seg = dsp.Segmenter(vad=FakeVad(), wake_gate=gate, in_idle=True)

    produced = []
    for frame in _frames(10):
        produced.extend(seg.process(frame))

    assert [e.type for e in produced if e.type == EventType.WAKE_DETECTED] == [EventType.WAKE_DETECTED]
    assert metrics.METRICS.snapshot()["wake_events_by_source_1h"] == {"porcupine": 1.0}

    for frame in _frames(40):
        produced.extend(seg.process(frame))
    # The segmenter closes an utterance on trailing silence (END_SILENCE_MS).
    for frame in _silence(40):
        produced.extend(seg.process(frame))

    utterances = _utterance_events(produced)
    assert len(utterances) == 1, f"expected one capture, got {len(utterances)}"
    payload = utterances[0].payload
    assert payload["from_wake"] is True
    assert payload["source"] == "wake"
    # The 1.5 s pre-roll must be prepended so "Hey Buggu, pause kar" survives.
    assert len(payload["audio"]) >= dsp.WAKE_PRE_ROLL_MS // dsp.FRAME_MS * dsp.FRAME_SAMPLES
    metrics.METRICS.reset()


def test_hotkey_arming_opens_capture_without_porcupine() -> None:
    seg = dsp.Segmenter(vad=FakeVad(), wake_gate=FakeWakeGate(available=False), in_idle=True)
    seg.arm_wake("hotkey")
    produced = []
    for frame in _frames(40):
        produced.extend(seg.process(frame))
    for frame in _silence(40):
        produced.extend(seg.process(frame))
    assert len(_utterance_events(produced)) == 1


def test_unavailable_wake_gate_never_crashes_and_stays_gated() -> None:
    metrics.METRICS.reset()
    seg = dsp.Segmenter(vad=FakeVad(), wake_gate=FakeWakeGate(available=False), in_idle=True)
    produced = []
    for frame in _frames(80):
        produced.extend(seg.process(frame))
    assert _utterance_events(produced) == []
    metrics.METRICS.reset()


def test_upload_invariant_matrix() -> None:
    # The Phase 1 invariant, encoded now so Phase 1 can flip a single case.
    assert cloud_upload_allowed(State.IDLE, from_wake=False) is False
    assert cloud_upload_allowed(State.SLEEPING, from_wake=False) is False
    assert cloud_upload_allowed(State.IDLE, from_wake=True) is True
    assert cloud_upload_allowed(State.FOLLOWUP, from_wake=False) is True
    assert cloud_upload_allowed(State.LISTENING, from_wake=False) is True


def test_segmenter_reports_sensitivities_per_mode() -> None:
    gate = FakeWakeGate()
    seg = dsp.Segmenter(vad=FakeVad(), wake_gate=gate)
    seg.set_mode("sleeping")
    assert gate.modes[-1] == "sleeping"
    seg.set_mode("awake")
    assert gate.modes[-1] == "awake"
