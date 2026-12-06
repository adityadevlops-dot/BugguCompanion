"""Phase 2: voice re-enrollment must be possible after a bad first enrollment.

Auto-enrollment on the first wake means whoever speaks first becomes "the user".
These tests pin the correction path so that stays true.
"""

from __future__ import annotations

import numpy as np

from buggu import orchestrator as orch_mod
from buggu.events import State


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


class _FakeVerifier:
    def __init__(self, enabled: bool = True, accept: bool = True) -> None:
        self.enabled = enabled
        self.accept = accept
        self.threshold = 0.62
        self.last_score = 0.9
        self.last_reason = "test_double"
        self.enrolled: list[int] = []

    def enroll(self, audio: np.ndarray, persist: bool = True, replace: bool = False) -> bool:
        self.enrolled.append(len(audio))
        return True

    def is_enrolled_user(self, audio: np.ndarray) -> bool:
        return self.accept


def _build(verifier: _FakeVerifier):
    orch = object.__new__(orch_mod.Orchestrator)
    orch.state = State.LISTENING
    orch.turn_id = 0
    orch.voice_enabled = False
    orch._reenroll_pending = False
    orch._cancel_flag = False
    orch.speaker_verify = verifier
    orch.tts = _Tts()
    orch.ducker = _Duck()
    orch.loopback = type(
        "L",
        (),
        {
            "current_device_name": "t",
            "get_recent": lambda self, n: np.zeros(n, dtype=np.float32),
            "estimate_delay_ms": lambda self, a, b: 0,
            "is_playback_bleed": lambda self, a: (False, 0.0),
        },
    )()
    orch.aec = type(
        "A",
        (),
        {
            "maybe_recalibrate": lambda self, d, x: None,
            "process": lambda self, a, r: a,
        },
    )()
    orch._transitions: list[tuple[str, str]] = []

    def _transition(new_state: State, reason: str = "", status_text: str = "") -> None:
        orch.state = new_state
        orch._transitions.append((new_state.value, reason))

    orch._transition = _transition  # type: ignore[method-assign]
    orch.post_event = lambda ev: None  # type: ignore[method-assign]
    return orch


def test_request_reenroll_arms_next_utterance() -> None:
    orch = _build(_FakeVerifier())
    reply = orch.request_reenroll()
    assert orch._reenroll_pending is True
    assert "awaaz" in reply.lower() or "voice" in reply.lower()


def test_reenroll_refused_when_verification_disabled() -> None:
    orch = _build(_FakeVerifier(enabled=False))
    reply = orch.request_reenroll()
    assert orch._reenroll_pending is False
    assert "off" in reply.lower()


def test_reenroll_consumes_flagged_utterance_and_clears_flag(monkeypatch) -> None:
    """The flagged turn must enroll the speaker and NOT be gated by the old print."""
    verifier = _FakeVerifier(accept=False)  # would normally reject everything
    orch = _build(verifier)
    orch.request_reenroll()

    calls: list[int] = []

    def fake_transcribe(audio, turn_id, cause):
        calls.append(turn_id)
        return "hello there", None

    monkeypatch.setattr(orch_mod, "transcribe_segment_with_meta", fake_transcribe)

    import asyncio

    asyncio.run(
        orch._run_utterance_turn(
            1, np.zeros(int(16000 * 2.0), dtype=np.float32), require_wake=False, from_wake=True
        )
    )

    assert verifier.enrolled and verifier.enrolled[0] == int(16000 * 2.0)
    assert orch._reenroll_pending is False
    # Re-enrollment happens before verification, so a rejecting verifier must not
    # have blocked it (proved by `enrolled` being non-empty).
    assert calls == [], "re-enrollment should not need a cloud STT call"
