"""Regression tests for the hotkey wake fallback.

History: on Python 3.13 ``ctypes.wintypes`` is no longer imported implicitly.
``HotkeyWake._run`` registered the hotkey, then died on ``ctypes.wintypes.MSG()``
before reaching the message loop, so Ctrl+Alt+Space looked registered but never
fired.  These tests fail loudly on that regression.
"""

import asyncio
import sys
import time

import pytest

from buggu import config
from buggu.events import Event, EventType, State
from buggu.wake.hotkey import WM_HOTKEY, HotkeyWake, _parse_combination


def test_hotkey_config_is_importable_without_preimporting_wintypes() -> None:
    """`ctypes.wintypes` must be imported by the module itself, not by luck."""
    assert "ctypes.wintypes" in sys.modules


def test_parse_combination_accepts_multi_modifier() -> None:
    mods, vk = _parse_combination("ctrl+alt+space")
    assert vk == 0x20
    assert mods & 0x0002  # MOD_CONTROL
    assert mods & 0x0001  # MOD_ALT


def test_parse_combination_rejects_unknown_token() -> None:
    with pytest.raises(ValueError):
        _parse_combination("ctrl+nonsense")


def test_configured_hotkey_matches_env_or_default() -> None:
    assert isinstance(config.WAKE_HOTKEY, str) and config.WAKE_HOTKEY
    assert "+" in config.WAKE_HOTKEY


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 RegisterHotKey only")
def test_message_pump_survives_and_delivers_callback() -> None:
    """Register for real, then post WM_HOTKEY to the pump thread.

    This is the exact failure mode that silenced the hotkey: if the pump dies on
    an exception the callback never runs and ``registered`` stays True.
    """
    fired: list[float] = []
    wake = HotkeyWake("ctrl+alt+f19", lambda: fired.append(time.monotonic()))
    try:
        if not wake.start():
            pytest.skip(f"RegisterHotKey unavailable here: {wake.error}")
        assert wake._thread is not None and wake._thread.is_alive()
        assert not wake.error, f"pump reported an error: {wake.error}"

        # Deliver the hotkey message the same way user32 would.
        import ctypes
        import ctypes.wintypes as wintypes

        ctypes.windll.user32.PostThreadMessageW(
            wake._thread_id, WM_HOTKEY, 0xB000, 0
        )
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not fired:
            time.sleep(0.02)
        assert fired, "hotkey message was never delivered to the callback"
        assert not wake.error, f"pump died after delivery: {wake.error}"
    finally:
        wake.stop()


def _stub_orchestrator() -> object:
    """Minimal Orchestrator good enough to run ``_handle_event`` in isolation."""
    from buggu.orchestrator import Orchestrator

    orch = object.__new__(Orchestrator)
    orch.state = State.IDLE
    orch.turn_id = 4
    orch._sleeping = False
    orch._in_followup = False
    orch._continuous_mode = False
    orch._turn_task = None
    orch._armed: list[str] = []
    orch._acked: list[int] = []

    class _Dsp:
        def __init__(self, sink: list[str]) -> None:
            self.sink = sink
            self.degraded_mode = True

        def arm_wake(self, source: str = "hotkey") -> None:
            self.sink.append(source)

    orch.dsp = _Dsp(orch._armed)

    async def _cancel_turn() -> None:
        return None

    async def _run_wake_ack(tid: int) -> None:
        orch._acked.append(tid)

    orch._cancel_turn = _cancel_turn  # type: ignore[method-assign]
    orch._run_wake_ack = _run_wake_ack  # type: ignore[method-assign]
    return orch


def test_hotkey_event_arms_capture_and_acks() -> None:
    """The WAKE_HOTKEY event used to be posted and silently dropped."""

    async def run() -> object:
        orch = _stub_orchestrator()
        await orch._handle_event(  # type: ignore[attr-defined]
            Event(EventType.WAKE_HOTKEY, payload={"source": "hotkey"})
        )
        task = orch._turn_task  # type: ignore[attr-defined]
        if task is not None:
            await task
        return orch

    orch = asyncio.run(run())
    assert orch._armed == ["hotkey"], "hotkey must open the local capture window"
    assert orch._acked == [5], "hotkey must run the wake acknowledgement turn"
