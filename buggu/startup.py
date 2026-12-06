"""Startup notice: say which wake engine is actually running.

The old notice was hardcoded on *Porcupine configuration*, so on a machine with
no Picovoice key it printed "wake word offline, using the hotkey fallback"
whether or not offline Whisper had started.  On this laptop Whisper was live and
hearing the wake word, and the console still said the wake word was offline.  A
message that lies about the engine is worse than no message: it sends the user
hunting for a `.ppn` file instead of trusting a gate that works.

This module builds the notice from the objects the pipeline really built
(:class:`buggu.dsp.DSPWorker`), not from the environment.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class WakeStatus:
    """What the live pipeline actually ended up with."""

    engine: str            # "whisper" | "porcupine" | "none"
    available: bool        # a spoken wake engine is listening
    model: str = ""        # whisper model name or .ppn basename
    model_path: str = ""
    degraded_reason: str = ""
    hotkey: str = ""
    hotkey_active: bool = False
    # Whether the live gate reports successful decodes.  Kept separate from
    # ``available`` because a loaded model is not a working gate.
    detail: str = ""

    @property
    def spoken_wake(self) -> bool:
        return self.available and self.engine in ("whisper", "porcupine")


def status_from_worker(dsp_worker, hotkey=None) -> WakeStatus:
    """Read the truth off a ``DSPWorker`` and its gate.

    Deliberately tolerant: this runs during startup, and a missing attribute must
    produce a warning, not a crash before the window appears.

    ``hotkey`` is the live ``HotkeyWake`` object (or None).  It is passed in
    rather than inferred from config because config says "allowed", and what
    matters is "did RegisterHotKey actually succeed".
    """
    engine = getattr(dsp_worker, "wake_engine", "none") or "none"
    available = bool(getattr(dsp_worker, "porcupine_active", False))
    reason = getattr(dsp_worker, "degraded_reason", "") or ""
    gate = getattr(dsp_worker, "_wake_gate", None)

    model = ""
    model_path = ""
    detail = ""
    if gate is not None:
        if engine == "whisper":
            model = getattr(gate, "model_name", "") or ""
            try:
                model_path = _whisper_path(model)
            except Exception:  # noqa: BLE001 - path is informational only
                model_path = model
            stats = getattr(gate, "stats", {}) or {}
            threads = int(stats.get("cpu_threads", 0) or 0)
            detail = (
                f"silence_end={getattr(gate, '_silence_end', 0) / 16000:.2f}s"
                + (f", cpu_threads={threads}" if threads else "")
            )
        elif engine == "porcupine":
            ppn = getattr(gate, "_ppn_path", "")
            model = Path(str(ppn)).name if ppn else ""
            model_path = str(ppn) if ppn else ""

    return WakeStatus(
        engine=engine,
        available=available,
        model=model,
        model_path=model_path,
        degraded_reason="" if available else (reason or "unknown"),
        hotkey=_hotkey_combo(),
        hotkey_active=bool(getattr(hotkey, "registered", False)),
        detail=detail,
    )


def _whisper_path(model: str) -> str:
    if not model:
        return ""
    from faster_whisper.utils import download_model

    return str(download_model(model, local_files_only=True))


def _hotkey_combo() -> str:
    try:
        from .config import WAKE_HOTKEY

        return WAKE_HOTKEY
    except Exception:  # noqa: BLE001
        return ""


def describe(status: WakeStatus) -> tuple[str, str]:
    """Return ``(level, message)`` where level is ``ok``, ``warn`` or ``loud``.

    ``loud`` means there is no spoken wake word at all: the user can only open a
    capture with the hotkey or the orb.  That is a real product limitation and
    belongs on stderr, not in a debug log nobody reads.
    """
    if status.engine == "whisper" and status.available:
        message = (
            f"Wake word: offline Whisper '{status.model}' is active "
            f"(local decode, no cloud, no key"
            + (f", {status.detail}" if status.detail else "")
            + "). Say 'Buggu' to wake me."
        )
        return "ok", message

    if status.engine == "porcupine" and status.available:
        message = (
            f"Wake word: Porcupine keyword '{status.model}' is active "
            "(local, no cloud). Say 'Buggu' to wake me."
        )
        return "ok", message

    reason = status.degraded_reason or "no local wake engine started"
    if status.engine == "whisper":
        message = (
            f"WAKE WARNING: offline Whisper was selected but did NOT start ({reason}). "
            "There is no spoken wake word. "
        )
    elif status.engine == "porcupine":
        message = (
            f"WAKE WARNING: Porcupine was selected but did NOT start ({reason}). "
            "There is no spoken wake word. "
        )
    else:
        message = "WAKE WARNING: no local wake engine is configured. There is no spoken wake word. "

    if status.hotkey_active and status.hotkey:
        message += (
            f"Wake Buggu with the {status.hotkey} hotkey or by clicking the orb. "
            "Nothing is uploaded until you do."
        )
        return "warn", message

    message += (
        "The hotkey fallback is disabled too, so the orb click is the ONLY way in. "
        "Set BUGGU_ENABLE_HOTKEY_WAKE=true or fix the wake engine."
    )
    return "loud", message
