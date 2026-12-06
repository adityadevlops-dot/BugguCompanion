"""The startup notice must name the engine that actually started.

The bug this guards: the old notice keyed off ``PICOVOICE_ACCESS_KEY``, so it
printed "wake word offline, using the hotkey fallback" on a laptop where offline
Whisper was live and hearing the wake word.  A message that names the wrong
engine sends the user hunting for a ``.ppn`` file instead of trusting a gate that
works.

So these tests build fake workers that look like ``DSPWorker`` and check the
three levels: ok (spoken wake), warn (hotkey only), loud (nothing at all).
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from buggu import startup


class _FakeGate:
    def __init__(self, available: bool = True, error: str = "") -> None:
        self.available = available
        self.error = error
        self.model_name = "base.en"
        self._silence_end = int(16000 * 0.55)
        self.stats = {"cpu_threads": 0.0}


@dataclass
class _FakeWorker:
    wake_engine: str
    porcupine_active: bool
    degraded_reason: str = ""
    _wake_gate: object | None = None


def _whisper_worker(available: bool = True, error: str = "") -> _FakeWorker:
    gate = _FakeGate(available=available, error=error)
    return _FakeWorker(
        wake_engine="whisper",
        porcupine_active=available,
        degraded_reason="" if available else (error or "init_error"),
        _wake_gate=gate,
    )


def test_working_whisper_gate_is_reported_as_ok_and_names_the_model() -> None:
    status = startup.status_from_worker(_whisper_worker(), hotkey=None)
    level, message = startup.describe(status)
    assert level == "ok"
    assert "offline Whisper" in message
    assert "'base.en'" in message
    assert "softmax" not in message.lower()
    # The words that used to lie about the engine must be gone.
    assert "hotkey fallback" not in message
    assert "offline" not in message.replace("offline Whisper", "")


def test_whisper_that_failed_to_start_with_a_hotkey_is_a_warning() -> None:
    class _Hotkey:
        registered = True

    status = startup.status_from_worker(
        _whisper_worker(available=False, error="init_error:ImportError"), hotkey=_Hotkey()
    )
    level, message = startup.describe(status)
    assert level == "warn"
    assert "did NOT start" in message
    assert "init_error:ImportError" in message
    assert "There is no spoken wake word" in message
    assert "hotkey" in message.lower()


def test_no_wake_engine_and_no_hotkey_is_loud() -> None:
    status = startup.status_from_worker(
        _FakeWorker(wake_engine="none", porcupine_active=False, degraded_reason="wake_gate_disabled"),
        hotkey=None,
    )
    level, message = startup.describe(status)
    assert level == "loud", "there is no way to wake Buggu by voice or keyboard"
    assert "ONLY way in" in message
    assert "BUGGU_ENABLE_HOTKEY_WAKE" in message


def test_hotkey_is_only_reported_active_when_it_registered() -> None:
    class _Unregistered:
        registered = False

    status = startup.status_from_worker(_whisper_worker(available=False), hotkey=_Unregistered())
    assert status.hotkey_active is False
    assert startup.describe(status)[0] == "loud"


def test_porcupine_engine_names_the_keyword_file() -> None:
    gate = type(
        "G",
        (),
        {"available": True, "error": "", "_ppn_path": "/models/hey_buggu_windows.ppn"},
    )()
    worker = _FakeWorker(wake_engine="porcupine", porcupine_active=True, _wake_gate=gate)
    status = startup.status_from_worker(worker, hotkey=None)
    level, message = startup.describe(status)
    assert level == "ok"
    assert "Porcupine" in message
    assert "hey_buggu_windows.ppn" in message


def test_status_never_crashes_on_a_bare_worker() -> None:
    """Startup must not fail before the window appears, whatever the object is."""
    worker = type("W", (), {})()
    status = startup.status_from_worker(worker, hotkey=None)
    assert status.engine == "none"
    assert status.available is False
    assert startup.describe(status)[0] in ("warn", "loud")


@pytest.mark.parametrize("engine", ["whisper", "porcupine", "none"])
def test_spoken_wake_property_tracks_availability(engine: str) -> None:
    status = startup.WakeStatus(engine=engine, available=True)
    assert status.spoken_wake is (engine in ("whisper", "porcupine"))
