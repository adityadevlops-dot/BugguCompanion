"""Shared State Machine enums, Event types, and structured TurnLogger."""

from dataclasses import dataclass, field
from enum import Enum
import logging
from logging.handlers import RotatingFileHandler
import time
from typing import Any

from .config import STATE_LOG_PATH


class State(str, Enum):
    IDLE = "idle"
    SLEEPING = "sleeping"
    DEGRADED = "degraded"  # UI-only: wake gate unavailable (orb turns orange)
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"
    FOLLOWUP = "followup"
    ALERT = "alert"


class EventType(str, Enum):
    WAKE_DETECTED = "WAKE_DETECTED"
    WAKE_HOTKEY = "WAKE_HOTKEY"
    WAKE_DEGRADED = "WAKE_DEGRADED"
    SPEECH_START = "SPEECH_START"
    UTTERANCE_READY = "UTTERANCE_READY"
    BARGE_IN = "BARGE_IN"
    TURN_DONE = "TURN_DONE"
    STATE_TIMEOUT = "STATE_TIMEOUT"
    AUDIO_STALL = "AUDIO_STALL"
    PROACTIVE_SPEAK = "PROACTIVE_SPEAK"
    SHUTDOWN = "SHUTDOWN"


@dataclass
class Event:
    type: EventType
    payload: Any = None
    turn_id: int = 0
    ts: float = field(default_factory=time.monotonic)


class _RedactionFilter(logging.Filter):
    """Redact every log record, not just the ones that go through ``log_turn``.

    Audit (docs/PHASE_7_REPORT.md): only 49 of 204 log call sites used
    ``log_turn``, which is the only place that called ``redact_pii``.  The other
    155 called ``LOG.info``/``LOG.warning``/``LOG.error`` directly, so any phone
    number, email, key or OTP that appeared in those messages was written to
    ``logs/buggu_debug.log`` verbatim.

    Redacting in a handler-level filter fixes all of them at once, including
    future call sites, instead of relying on every author to remember.  It is
    applied *in addition* to ``log_turn``'s redaction; ``redact_pii`` is
    idempotent (a ``[REDACTED_PHONE]`` marker is not itself a number), so double
    redaction is harmless.
    """

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003 - logging API
        from .secrets_mgr import redact_pii

        try:
            rendered = record.getMessage()
            redacted = redact_pii(rendered)
            if redacted != rendered:
                # Collapse args so the formatter does not re-apply them to the
                # already-redacted text.
                record.msg = redacted
                record.args = ()
        except Exception:
            # Never let redaction break logging; but do not silently write the
            # un-redacted message either — mark it as failed.
            record.msg = "[LOG_REDACTION_FAILED]"
            record.args = ()
        return True


def _create_logger() -> logging.Logger:
    logger = logging.getLogger("buggu.pipeline")
    if not logger.handlers:
        logger.setLevel(logging.INFO)
        handler = RotatingFileHandler(
            STATE_LOG_PATH, maxBytes=1_000_000, backupCount=2, encoding="utf-8"
        )
        fmt = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s", "%H:%M:%S")
        handler.setFormatter(fmt)
        handler.addFilter(_RedactionFilter())
        logger.addHandler(handler)
    return logger


LOG = _create_logger()


def log_turn(turn_id: int, component: str, message: str) -> None:
    """Log structured event with turn ID and PII redaction."""
    from .secrets_mgr import redact_pii

    LOG.info(f"turn={turn_id:04d} | {component:<12} | {redact_pii(message)}")


def log_transition(turn_id: int, old_state: State, new_state: State, reason: str = "") -> None:
    """Log every state transition."""
    suffix = f" ({reason})" if reason else ""
    LOG.info(f"turn={turn_id:04d} | STATE        | {old_state.value.upper()} -> {new_state.value.upper()}{suffix}")
