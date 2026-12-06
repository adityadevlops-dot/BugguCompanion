"""Study Mode event bus and detector signal definitions.

Detectors publish signals onto StudyEventBus; classifier & NudgePolicy consume them
in later phases. No detectors or nudge rules are implemented here.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import time
from typing import Any, Callable, Union


@dataclass(frozen=True)
class ForegroundChanged:
    process: str
    aumid: str = ""
    hwnd: int = 0
    fullscreen_d3d: bool = False
    ts: float = field(default_factory=time.monotonic)


@dataclass(frozen=True)
class TabChanged:
    domain: str
    video_id: str = ""
    channel: str = ""
    category: str = ""
    is_shorts: bool = False
    audible: bool = False
    duration_s: int = 0
    ts: float = field(default_factory=time.monotonic)


@dataclass(frozen=True)
class MediaChanged:
    app: str
    is_playing: bool
    title: str = ""
    ts: float = field(default_factory=time.monotonic)


@dataclass(frozen=True)
class VisionSignal:
    kind: str  # e.g., "present", "away", "drowsy", "phone", "looking_down"
    confidence: float = 1.0
    pitch_deg: float = 0.0
    ts: float = field(default_factory=time.monotonic)


@dataclass(frozen=True)
class InputIdle:
    idle_s: float
    is_typing: bool = False
    ts: float = field(default_factory=time.monotonic)


StudySignal = Union[ForegroundChanged, TabChanged, MediaChanged, VisionSignal, InputIdle]


class StudyEventBus:
    """Lightweight synchronous pub/sub bus for Study Mode signals."""

    def __init__(self) -> None:
        self._subscribers: dict[type, list[Callable[[Any], None]]] = defaultdict(list)
        self._wildcard: list[Callable[[Any], None]] = []

    def subscribe(self, signal_type: type | None, callback: Callable[[Any], None]) -> None:
        if signal_type is None:
            self._wildcard.append(callback)
        else:
            self._subscribers[signal_type].append(callback)

    def publish(self, signal: StudySignal) -> None:
        for cb in list(self._subscribers.get(type(signal), ())):
            cb(signal)
        for cb in list(self._wildcard):
            cb(signal)
