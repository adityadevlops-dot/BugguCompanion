"""Buggu Study Mode package: state machine, persistence, check-in, stats, event bus, and policy stub."""

from .checkin import CheckInDialog, StudyConfig, parse_one_sentence_start
from .classify import (
    LABEL_DISTRACTION,
    LABEL_NEUTRAL,
    LABEL_PENDING,
    LABEL_STUDY,
    Classification,
    StudyClassifier,
)
from .engine import Clock, FakeClock, RealClock, StudyManager, StudyState
from .events import (
    ForegroundChanged,
    InputIdle,
    MediaChanged,
    StudyEventBus,
    TabChanged,
    VisionSignal,
)
from .policy import Action, ActionKind, NudgePolicy
from .smtc_events import SMTCEventMonitor
from .stats import compute_session_summary, format_spoken_summary
from .store import StudyStore, get_study_stats
from .win_events import (
    WinEventMonitor,
    get_input_idle_seconds,
    is_fullscreen_d3d,
    minimize_window_safe,
)

__all__ = [
    "Action",
    "ActionKind",
    "CheckInDialog",
    "Clock",
    "FakeClock",
    "ForegroundChanged",
    "InputIdle",
    "MediaChanged",
    "NudgePolicy",
    "RealClock",
    "StudyConfig",
    "StudyEventBus",
    "StudyManager",
    "StudyState",
    "StudyStore",
    "TabChanged",
    "VisionSignal",
    "compute_session_summary",
    "format_spoken_summary",
    "get_study_stats",
    "parse_one_sentence_start",
]
