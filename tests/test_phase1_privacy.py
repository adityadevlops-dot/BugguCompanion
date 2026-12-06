"""Phase 1 contract: microphone audio never reaches a cloud STT in IDLE/SLEEPING.

Before Phase 1 there were two leaks:
1. ``_run_sleep_wake_check`` transcribed SLEEPING audio to look for a spoken
   wake phrase.
2. ``_run_utterance_turn`` transcribed first and only afterwards looked for the
   wake word, so an armed IDLE capture could still be uploaded.

These tests drive the real ``Orchestrator._handle_event`` / ``_run_utterance_turn``
with ``transcribe_segment_with_meta`` patched, so a passing test means the cloud
function was genuinely never called.
"""

import asyncio
from typing import Any

import numpy as np
import pytest

from buggu import metrics, orchestrator as orch_mod
from buggu.drop_reasons import DropReason
from buggu.events import Event, EventType, State


# --------------------------------------------------------------- test doubles
class _Duck:
    def duck(self) -> None:
        return None

    def restore(self) -> None:
        return None


class _Tts:
    def __init__(self) -> None:
        self.spoken: list[str] = []

    async def play_wake_ack(self) -> None:
        return None

    async def synthesize_and_enqueue(self, text: str) -> None:
        self.spoken.append(text)

    async def wait_until_drained(self, timeout: float = 5.0) -> None:
        return None

    def flush(self) -> None:
        return None


class _Dsp:
    degraded_mode = True

    def __init__(self) -> None:
        self.armed: list[str] = []
        self.modes: list[str] = []
        self.gates: list[dict[str, Any]] = []

    def arm_wake(self, source: str = "hotkey") -> None:
        self.armed.append(source)

    def set_mode(self, mode: str) -> None:
        self.modes.append(mode)

    def set_gate(self, *args: Any, **kwargs: Any) -> None:
        self.gates.append(kwargs)


class _Speaker:
    threshold = 0.62
    last_score = None
    last_reason = "test_double"

    def is_enrolled_user(self, audio: np.ndarray) -> bool:
        return True

    def enroll(self, audio: np.ndarray, persist: bool = True, replace: bool = False) -> bool:
        return True


class _Loopback:
    current_device_name = "test"

    def get_recent(self, n: int) -> np.ndarray:
        return np.zeros(n, dtype=np.float32)

    def estimate_delay_ms(self, a: np.ndarray, b: np.ndarray) -> int:
        return 0

    def is_playback_bleed(self, audio: np.ndarray) -> tuple[bool, float]:
        return False, 0.0


class _Aec:
    def maybe_recalibrate(self, device: str, delay: int) -> None:
        return None

    def process(self, audio: np.ndarray, ref: np.ndarray) -> np.ndarray:
        return audio


def _build() -> Any:
    orch = object.__new__(orch_mod.Orchestrator)
    orch.state = State.IDLE
    orch.turn_id = 0
    orch.voice_enabled = False
    orch._sleeping = False
    orch._cancel_flag = False
    orch._in_followup = False
    orch._continuous_mode = False
    orch._quiet_mode = False
    orch._budget_warning_pending = False
    orch._reenroll_pending = False
    orch._turn_task = None
    orch._study_utterance_handler = None
    orch._sleep_entered_at = 0.0
    orch.dsp = _Dsp()
    orch.tts = _Tts()
    orch.ducker = _Duck()
    orch.loopback = _Loopback()
    orch.aec = _Aec()
    orch.speaker_verify = _Speaker()
    orch.on_state_change = lambda st, txt: None
    orch._transitions: list[tuple[str, str]] = []

    def _transition(new_state: State, reason: str = "", status_text: str = "") -> None:
        orch.state = new_state
        orch._transitions.append((new_state.value, reason))

    def _cancel_turn_sync() -> Any:
        async def _inner() -> None:
            return None

        return _inner()

    orch._transition = _transition  # type: ignore[method-assign]
    orch._cancel_turn = _cancel_turn_sync  # type: ignore[method-assign]

    async def _run_wake_ack(tid: int) -> None:
        orch.turn_id = tid

    async def _run_wake_from_sleep(tid: int) -> None:
        orch._sleeping = False

    orch._run_wake_ack = _run_wake_ack  # type: ignore[method-assign]
    orch._run_wake_from_sleep = _run_wake_from_sleep  # type: ignore[method-assign]

    def post_event(ev: Event) -> None:
        orch._posted = getattr(orch, "_posted", []) + [ev]

    orch.post_event = post_event  # type: ignore[method-assign]
    return orch


def _audio(seconds: float = 2.0) -> np.ndarray:
    return np.zeros(int(16000 * seconds), dtype=np.float32)


@pytest.fixture()
def uploads(monkeypatch):
    """Patch the single cloud-egress point and record every call.

    The LLM is also stubbed: without this the allowed-upload tests would make a
    real paid Groq call.  Tests must be hermetic.
    """
    calls: list[tuple[float, str]] = []

    def fake_transcribe(audio: np.ndarray, turn_id: int, cause: Any):
        calls.append((len(audio) / 16000.0, getattr(cause, "value", str(cause))))
        return "hello there", None

    def fake_llm(text: str, turn_id: int, on_sentence: Any, should_cancel: Any) -> str:
        on_sentence("stubbed reply")
        return "stubbed reply"

    monkeypatch.setattr(orch_mod, "transcribe_segment_with_meta", fake_transcribe)
    monkeypatch.setattr(orch_mod, "run_llm_streaming", fake_llm)
    return calls


# --------------------------------------------------------------------- tests
def test_sleeping_utterance_is_never_uploaded(uploads) -> None:
    """The old ``_run_sleep_wake_check`` leak."""
    metrics.METRICS.reset()
    orch = _build()
    orch._sleeping = True
    orch.state = State.SLEEPING

    asyncio.run(orch._handle_event(Event(EventType.UTTERANCE_READY, payload={"audio": _audio(3.0)})))

    assert uploads == [], f"SLEEPING audio reached cloud STT: {uploads}"
    snap = metrics.METRICS.snapshot()
    assert snap["precloud_blocked_seconds_1h"].get("sleeping_no_wake", 0) > 0
    metrics.METRICS.reset()


def test_sleeping_hotkey_wakes_without_upload(uploads) -> None:
    """Sleep mode must remain escapable with the hotkey (the only wake we have)."""

    async def scenario() -> Any:
        orch = _build()
        orch._sleeping = True
        orch.state = State.SLEEPING
        await orch._handle_event(Event(EventType.WAKE_HOTKEY, payload={"source": "hotkey"}))
        if orch._turn_task is not None:
            await orch._turn_task
        return orch

    orch = asyncio.run(scenario())
    assert uploads == [], "waking from sleep must not upload audio"
    assert orch._sleeping is False, "hotkey did not leave SLEEPING"


def test_idle_utterance_without_wake_is_never_uploaded(uploads) -> None:
    """The post-STT wake-check leak: IDLE must be blocked *before* the network."""
    metrics.METRICS.reset()
    orch = _build()
    orch.state = State.IDLE

    asyncio.run(
        orch._run_utterance_turn(1, _audio(2.5), require_wake=True, from_wake=False)
    )

    assert uploads == [], f"IDLE audio reached cloud STT: {uploads}"
    snap = metrics.METRICS.snapshot()
    assert snap["precloud_blocked_seconds_1h"].get("idle_no_wake", 0) > 0
    metrics.METRICS.reset()


def test_wake_triggered_utterance_is_uploaded_exactly_once(uploads) -> None:
    """The intended path must still work, or the gate is useless."""
    metrics.METRICS.reset()
    orch = _build()
    orch.state = State.LISTENING

    asyncio.run(
        orch._run_utterance_turn(2, _audio(2.0), require_wake=False, from_wake=True)
    )

    assert len(uploads) == 1, f"expected exactly one upload, got {uploads}"
    seconds, cause = uploads[0]
    assert cause == metrics.UploadCause.WAKE_TRIGGERED.value
    assert seconds == pytest.approx(2.0, abs=0.05)
    metrics.METRICS.reset()


def test_followup_utterance_is_uploaded(uploads) -> None:
    """FOLLOWUP is licence-by-conversation: allowed, tagged as followup."""
    metrics.METRICS.reset()
    orch = _build()
    orch.state = State.FOLLOWUP

    asyncio.run(
        orch._run_utterance_turn(3, _audio(1.5), require_wake=False, from_wake=False)
    )

    assert len(uploads) == 1
    assert uploads[0][1] == metrics.UploadCause.FOLLOWUP.value
    metrics.METRICS.reset()


def test_invariant_helper_has_no_idle_loophole() -> None:
    """Guard the helper itself against a future regression."""
    assert orch_mod.cloud_upload_allowed(State.IDLE, from_wake=False) is False
    assert orch_mod.cloud_upload_allowed(State.SLEEPING, from_wake=False) is False
    assert orch_mod.cloud_upload_allowed(State.IDLE, from_wake=True) is True
    assert orch_mod.cloud_upload_allowed(State.LISTENING, from_wake=False) is True


def test_sleep_path_has_no_undefined_sleep_wake_helper() -> None:
    """``_is_sleep_wakeup`` was referenced but never defined (latent NameError)."""
    import inspect

    src = inspect.getsource(orch_mod)
    assert "_is_sleep_wakeup" not in src, "dead reference to an undefined helper"
    # Structural check beats text matching: the method itself must be gone.
    assert not hasattr(orch_mod.Orchestrator, "_run_sleep_wake_check"), (
        "the leaking SLEEPING transcription path is back"
    )
    assert hasattr(orch_mod.Orchestrator, "_run_wake_from_sleep")
