"""Phase 0 metrics: reason-coded counters with a rolling one-hour window.

Every place audio is dropped, accepted for upload, or fails at a provider calls
one of the ``record_*`` helpers here.  Counters are keyed by enum values (never
free text) so the baseline table and later phase gates can be computed without
grepping log prose.

Exports:
    * one compact line in ``logs/buggu_debug.log`` every 60 s (prefix ``METRICS|``)
    * ``logs/metrics_latest.json`` every 60 s (read by ``tools/baseline_run.py``)
    * ``python main.py --metrics`` prints the same table on demand
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import deque
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Optional

from .config import LOGS_DIR
from .drop_reasons import DropReason
from .events import LOG

WINDOW_SEC = 3600.0
METRICS_SNAPSHOT_PATH = LOGS_DIR / "metrics_latest.json"
_EXPORT_INTERVAL_SEC = 60.0
_MAX_EVENTS_PER_SERIES = 50_000
# Longest retention we keep for any series (so a 1 h and a 24 h read agree).
_MAX_RETENTION_SEC = 24 * 3600.0


class UploadCause(str, Enum):
    """Why a segment was allowed to leave the machine for cloud STT."""

    WAKE_TRIGGERED = "wake_triggered"
    FOLLOWUP = "followup"
    IDLE_VAD = "idle_vad"
    SLEEP_VAD = "sleep_vad"
    OTHER = "other"


class MetricSeries:
    """A rolling window of weighted events plus a lifetime total."""

    __slots__ = ("_events", "_total", "_lock")

    def __init__(self) -> None:
        self._events: deque[tuple[float, float]] = deque(maxlen=_MAX_EVENTS_PER_SERIES)
        self._total: float = 0.0
        self._lock = threading.Lock()

    def add(self, weight: float = 1.0, now: Optional[float] = None) -> None:
        ts = time.monotonic() if now is None else now
        with self._lock:
            self._events.append((ts, float(weight)))
            self._total += float(weight)

    def _prune(self, now: float, window: float) -> None:
        """Drop entries older than the widest window we may ever ask about.

        Pruning must not be destructive for shorter queries: a 1-hour snapshot
        followed by a 3-hour query must still see the older samples.  Entries
        are therefore only trimmed beyond ``_MAX_RETENTION_SEC``.
        """
        cutoff = now - max(window, _MAX_RETENTION_SEC)
        while self._events and self._events[0][0] < cutoff:
            self._events.popleft()

    def window_sum(self, window: float = WINDOW_SEC, now: Optional[float] = None) -> float:
        ts = time.monotonic() if now is None else now
        cutoff = ts - window
        with self._lock:
            self._prune(ts, window)
            return sum(w for t, w in self._events if t >= cutoff)

    def total(self) -> float:
        with self._lock:
            return self._total


class Metrics:
    """Thread-safe registry of named series.  One process-wide instance exists."""

    def __init__(self, started_at: Optional[float] = None) -> None:
        self._lock = threading.RLock()
        self._series: dict[str, MetricSeries] = {}
        self.started_at = time.monotonic() if started_at is None else started_at
        self._exporter_thread: Optional[threading.Thread] = None
        self._export_stop = threading.Event()

    # ------------------------------------------------------------- internals
    def _series_for(self, key: str) -> MetricSeries:
        with self._lock:
            s = self._series.get(key)
            if s is None:
                s = MetricSeries()
                self._series[key] = s
            return s

    def increment(self, key: str, weight: float = 1.0) -> None:
        self._series_for(key).add(weight)

    def _matching(self, prefix: str) -> list[tuple[str, MetricSeries]]:
        with self._lock:
            return [(k, s) for k, s in self._series.items() if k == prefix or k.startswith(prefix + ":")]

    def _group_window(self, prefix: str, window: float, now: float) -> dict[str, float]:
        out: dict[str, float] = {}
        for key, series in self._matching(prefix):
            value = series.window_sum(window, now)
            if value:
                out[key[len(prefix) + 1 :] if ":" in key else key] = round(value, 3)
        return dict(sorted(out.items()))

    def window_by_cause(self, prefix: str, window: float = WINDOW_SEC) -> dict[str, float]:
        """Public read-only accessor: windowed sums grouped by the suffix after ':'."""
        return self._group_window(prefix, window, time.monotonic())

    def window_total(self, prefix: str, window: float = WINDOW_SEC) -> float:
        return sum(self.window_by_cause(prefix, window).values())

    def _group_total(self, prefix: str) -> dict[str, float]:
        out: dict[str, float] = {}
        for key, series in self._matching(prefix):
            value = series.total()
            if value:
                out[key[len(prefix) + 1 :] if ":" in key else key] = round(value, 3)
        return dict(sorted(out.items()))

    # ------------------------------------------------------------- recording
    def record_cloud_audio(self, cause: UploadCause | str, seconds: float) -> None:
        """Count audio actually sent to a cloud STT provider, split by cause."""
        c = cause.value if isinstance(cause, UploadCause) else str(cause)
        if seconds <= 0:
            return
        self.increment(f"cloud_audio_seconds:{c}", float(seconds))

    def record_wake(self, source: str) -> None:
        self.increment("wake_events")
        self.increment(f"wake_events_by_source:{source or 'unknown'}")

    def record_wake_rejected(self, reason: DropReason) -> None:
        self.increment(f"wake_rejected_by:{reason.value}")

    def record_precloud_block(self, reason: DropReason, seconds: float = 0.0) -> None:
        """Audio discarded locally before any network call."""
        self.increment(f"precloud_blocked_by:{reason.value}")
        if seconds > 0:
            self.increment(f"precloud_blocked_seconds:{reason.value}", float(seconds))

    def record_stt_drop(self, reason: DropReason) -> None:
        """A provider returned something, but the text was discarded."""
        self.increment(f"stt_dropped_by:{reason.value}")

    def record_tool_miss(self) -> None:
        self.increment("tool_miss")

    def record_stt_provider_error(self, provider: str, exc: BaseException) -> None:
        """Key provider errors so the *kind* of failure is countable.

        Windows' ``[WinError 10053]`` is not exposed as ``exc.errno``; it only
        appears in the message, so it is parsed too.  Nothing but the class name
        and a numeric code is recorded — never the message text (it can contain
        a URL with a token).
        """
        errno = getattr(exc, "errno", None)
        if errno is None:
            errno = getattr(exc, "winerror", None)
        if errno is None and exc.__cause__ is not None:
            errno = getattr(exc.__cause__, "errno", None) or getattr(exc.__cause__, "winerror", None)
        if errno is None:
            match = re.search(r"\[WinError (\d+)\]", str(exc))
            if match:
                errno = int(match.group(1))
        cls = type(exc).__name__
        self.increment(f"stt_provider_errors:{provider or 'unknown'}:{cls}:{errno if errno is not None else '-'}")

    def record_stt_retry_repaired(self, provider: str) -> None:
        """A transient socket failure was fixed by the fresh-connection retry."""
        self.increment(f"stt_retry_repaired:{provider or 'unknown'}")

    def record_stt_retry_exhausted(self, provider: str) -> None:
        """A transient socket failure survived every attempt (a real outage)."""
        self.increment(f"stt_retry_exhausted:{provider or 'unknown'}")

    def record_stt_language_repair(self, provider: str) -> None:
        """`multi` returned an unrelated language, and the `hi` re-run replaced it.

        This is a correctness signal, not a transport one: the first transcript
        was usable-looking text in the wrong language, which silently breaks
        intent parsing if nobody counts it.
        """
        self.increment(f"stt_lang_repair:{provider or 'unknown'}")

    # -------------------------------------------------------------- snapshot
    def snapshot(self, window: float = WINDOW_SEC) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            return {
                "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "uptime_sec": round(now - self.started_at, 1),
                "window_sec": window,
                "cloud_audio_seconds_1h": self._group_window("cloud_audio_seconds", window, now),
                "cloud_audio_seconds_total": self._group_total("cloud_audio_seconds"),
                "wake_events_1h": round(self._series_for("wake_events").window_sum(window, now), 3),
                "wake_events_by_source_1h": self._group_window("wake_events_by_source", window, now),
                "wake_rejected_by_1h": self._group_window("wake_rejected_by", window, now),
                "precloud_blocked_by_1h": self._group_window("precloud_blocked_by", window, now),
                "precloud_blocked_seconds_1h": self._group_window("precloud_blocked_seconds", window, now),
                "stt_dropped_by_1h": self._group_window("stt_dropped_by", window, now),
                "stt_provider_errors_1h": self._group_window("stt_provider_errors", window, now),
                "stt_retry_repaired_1h": self._group_window("stt_retry_repaired", window, now),
                "stt_retry_exhausted_1h": self._group_window("stt_retry_exhausted", window, now),
                "stt_lang_repair_1h": self._group_window("stt_lang_repair", window, now),
                "tool_miss_1h": round(self._series_for("tool_miss").window_sum(window, now), 3),
            }

    def format_table(self, window: float = WINDOW_SEC) -> str:
        snap = self.snapshot(window)
        lines: list[str] = []
        lines.append(f"cloud_audio_seconds(1h)  total={sum(snap['cloud_audio_seconds_1h'].values()):.1f}s")
        for cause in UploadCause:
            secs = snap["cloud_audio_seconds_1h"].get(cause.value, 0.0)
            lines.append(f"  - {cause.value:<15} {secs:8.1f}s")
        lines.append(f"wake_events(1h)          {snap['wake_events_1h']:.0f}")
        for source, count in (snap["wake_events_by_source_1h"] or {}).items():
            lines.append(f"  - {source:<15} {count:8.0f}")
        for label, key in (
            ("wake_rejected_by(1h)", "wake_rejected_by_1h"),
            ("precloud_blocked_by(1h)", "precloud_blocked_by_1h"),
            ("stt_dropped_by(1h)", "stt_dropped_by_1h"),
            ("stt_provider_errors(1h)", "stt_provider_errors_1h"),
            ("stt_retry_repaired(1h)", "stt_retry_repaired_1h"),
            ("stt_retry_exhausted(1h)", "stt_retry_exhausted_1h"),
            ("stt_lang_repair(1h)", "stt_lang_repair_1h"),
        ):
            values = snap[key] or {}
            lines.append(f"{label:<24} {'' if values else '0'}")
            for name, count in values.items():
                lines.append(f"  - {name:<34} {count:8.0f}")
        lines.append(f"tool_miss(1h)            {snap['tool_miss_1h']:.0f}")
        return "\n".join(lines)

    def to_json(self, window: float = WINDOW_SEC) -> str:
        return json.dumps(self.snapshot(window), ensure_ascii=False)

    def write_snapshot(self, path: Optional[Path] = None, window: float = WINDOW_SEC) -> bool:
        """Persist the current snapshot atomically.  Never raises.

        ``path=None`` resolves ``METRICS_SNAPSHOT_PATH`` at call time (not at def
        time) so tests and tools can redirect the file.
        """
        target = Path(path) if path is not None else METRICS_SNAPSHOT_PATH
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(target.suffix + ".tmp")
            tmp.write_text(self.to_json(window), encoding="utf-8")
            tmp.replace(target)
            return True
        except Exception as exc:  # noqa: BLE001 - metrics must never break audio
            LOG.warning(f"METRICS write failed: {type(exc).__name__}")
            return False

    def log_snapshot(self) -> None:
        summary = self.snapshot()
        cloud = summary["cloud_audio_seconds_1h"]
        LOG.info(
            "METRICS|cloud_1h=%.1fs|by_cause=%s|wake_1h=%.0f|wake_rejected=%s|precloud_blocked=%s|"
            "stt_dropped=%s|stt_errors=%s|stt_repaired=%s|stt_exhausted=%s|stt_lang_repair=%s|"
            "tool_miss=%.0f",
            sum(cloud.values()),
            json.dumps(cloud, separators=(",", ":")),
            summary["wake_events_1h"],
            json.dumps(summary["wake_rejected_by_1h"], separators=(",", ":")),
            json.dumps(summary["precloud_blocked_by_1h"], separators=(",", ":")),
            json.dumps(summary["stt_dropped_by_1h"], separators=(",", ":")),
            json.dumps(summary["stt_provider_errors_1h"], separators=(",", ":")),
            json.dumps(summary.get("stt_retry_repaired_1h") or {}, separators=(",", ":")),
            json.dumps(summary.get("stt_retry_exhausted_1h") or {}, separators=(",", ":")),
            json.dumps(summary.get("stt_lang_repair_1h") or {}, separators=(",", ":")),
            summary["tool_miss_1h"],
        )

    # -------------------------------------------------------------- exporter
    def start_exporter(self, interval: float = _EXPORT_INTERVAL_SEC) -> None:
        """Start a daemon thread that logs + persists the snapshot every interval."""
        if self._exporter_thread is not None and self._exporter_thread.is_alive():
            return
        self._export_stop.clear()

        def _loop() -> None:
            while not self._export_stop.wait(interval):
                try:
                    self.log_snapshot()
                    self.write_snapshot()
                except Exception as exc:  # noqa: BLE001 - keep the loop alive
                    logging.getLogger("buggu.pipeline").warning(f"METRICS exporter error: {exc}")

        self._exporter_thread = threading.Thread(target=_loop, name="BugguMetrics", daemon=True)
        self._exporter_thread.start()

    def stop_exporter(self) -> None:
        self._export_stop.set()
        if self._exporter_thread is not None:
            self._exporter_thread.join(timeout=2.0)
            self._exporter_thread = None

    def reset(self) -> None:
        """Test helper: clear every series."""
        with self._lock:
            self._series.clear()
        self.started_at = time.monotonic()


METRICS = Metrics()


# ---------------------------------------------------------------- module API
def record_cloud_audio(cause: UploadCause | str, seconds: float) -> None:
    METRICS.record_cloud_audio(cause, seconds)


def record_wake(source: str) -> None:
    METRICS.record_wake(source)


def record_wake_rejected(reason: DropReason) -> None:
    METRICS.record_wake_rejected(reason)


def record_precloud_block(reason: DropReason, seconds: float = 0.0) -> None:
    METRICS.record_precloud_block(reason, seconds)


def record_local_block(reason: DropReason, seconds: float = 0.0) -> None:
    """Alias used by the DSP segmenter for locally discarded audio."""
    METRICS.record_precloud_block(reason, seconds)


def record_stt_drop(reason: DropReason) -> None:
    METRICS.record_stt_drop(reason)


def record_tool_miss() -> None:
    METRICS.record_tool_miss()


def record_stt_provider_error(provider: str, exc: BaseException) -> None:
    METRICS.record_stt_provider_error(provider, exc)


def record_stt_retry_repaired(provider: str) -> None:
    METRICS.record_stt_retry_repaired(provider)


def record_stt_retry_exhausted(provider: str) -> None:
    METRICS.record_stt_retry_exhausted(provider)


def record_stt_language_repair(provider: str) -> None:
    METRICS.record_stt_language_repair(provider)


def read_last_snapshot(path: Optional[Path] = None) -> Optional[dict[str, Any]]:
    """Read the last persisted snapshot (used by --metrics and baseline_run)."""
    target = Path(path) if path is not None else METRICS_SNAPSHOT_PATH
    try:
        if not target.exists():
            return None
        data = json.loads(target.read_text(encoding="utf-8"))
        data["snapshot_age_sec"] = round(time.time() - target.stat().st_mtime, 1)
        return data
    except Exception:
        return None


def format_snapshot_file(data: dict[str, Any]) -> str:
    """Render a persisted snapshot dict as the same human table --metrics prints."""
    lines = [f"snapshot_age={data.get('snapshot_age_sec', '?')}s  generated_at={data.get('generated_at', '?')}"]
    cloud = data.get("cloud_audio_seconds_1h", {}) or {}
    lines.append(f"cloud_audio_seconds(1h)  total={sum(cloud.values()):.1f}s")
    for cause in UploadCause:
        lines.append(f"  - {cause.value:<15} {cloud.get(cause.value, 0.0):8.1f}s")
    lines.append(f"wake_events(1h)          {(data.get('wake_events_1h') or 0):.0f}")
    for label, key in (
        ("wake_rejected_by(1h)", "wake_rejected_by_1h"),
        ("precloud_blocked_by(1h)", "precloud_blocked_by_1h"),
        ("stt_dropped_by(1h)", "stt_dropped_by_1h"),
        ("stt_provider_errors(1h)", "stt_provider_errors_1h"),
        ("stt_retry_repaired(1h)", "stt_retry_repaired_1h"),
        ("stt_retry_exhausted(1h)", "stt_retry_exhausted_1h"),
        ("stt_lang_repair(1h)", "stt_lang_repair_1h"),
    ):
        values = data.get(key) or {}
        lines.append(f"{label:<24} {'' if values else '0'}")
        for name, count in values.items():
            lines.append(f"  - {name:<34} {count:8.0f}")
    lines.append(f"tool_miss(1h)            {(data.get('tool_miss_1h') or 0):.0f}")
    return "\n".join(lines)


def describe_reasons(reasons: Iterable[DropReason]) -> str:
    """Stable comma-joined reason codes for log lines (no free text)."""
    return ",".join(r.value for r in reasons)
