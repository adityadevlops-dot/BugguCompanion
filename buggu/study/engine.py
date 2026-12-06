"""Study Mode state machine, Clock abstraction, persistence/restore, and deterministic voice commands."""

from __future__ import annotations

from enum import Enum
import json
import re
import time
from typing import Any, Callable, Optional
import uuid

from ..nlu_normalize import normalize_hinglish, parse_duration_minutes
from ..events import LOG
from .checkin import CheckInDialog, StudyConfig, parse_one_sentence_start
from .classify import (
    LABEL_DISTRACTION,
    LABEL_NEUTRAL,
    LABEL_PENDING,
    LABEL_STUDY,
    Classification,
    StudyClassifier,
)
from .events import ForegroundChanged, InputIdle, MediaChanged, StudyEventBus, TabChanged, VisionSignal
from .extras import BreakCoach, SessionTaskQueue, get_due_reviews_hint, save_key_points_for_review, start_focus_music_if_allowed
from .policy import ActionKind, NudgePolicy
from .stats import compute_session_summary, format_spoken_summary
from .store import StudyStore
from .youtube_meta import fetch_youtube_metadata_async, get_cached_metadata


class StudyState(str, Enum):
    SETUP = "SETUP"
    FOCUS = "FOCUS"
    SHORT_BREAK = "SHORT_BREAK"
    LONG_BREAK = "LONG_BREAK"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"
    ABORTED = "ABORTED"


class Clock:
    def monotonic(self) -> float:
        raise NotImplementedError

    def wall(self) -> float:
        raise NotImplementedError


class RealClock(Clock):
    def monotonic(self) -> float:
        return time.monotonic()

    def wall(self) -> float:
        return time.time()


class FakeClock(Clock):
    """Deterministic clock for --simulate-study and unit tests."""

    def __init__(self, mono: float = 1000.0, wall: float = 1_764_730_000.0) -> None:
        self._mono = float(mono)
        self._wall = float(wall)

    def monotonic(self) -> float:
        return self._mono

    def wall(self) -> float:
        return self._wall

    def advance(self, seconds: float, wall_delta: Optional[float] = None) -> None:
        self._mono += float(seconds)
        self._wall += float(seconds if wall_delta is None else wall_delta)


_ACTIVE_STATES = {
    StudyState.SETUP,
    StudyState.FOCUS,
    StudyState.SHORT_BREAK,
    StudyState.LONG_BREAK,
    StudyState.PAUSED,
}

# A restored session is only kept if it plausibly still exists in the user's day.
# `tick()` counts *monotonic* time, so a session restored after the machine was
# off never advances and never expires: measured here, a 5-hour session from
# 36 hours ago was still FOCUS and blocked every new session with "pehle se chal
# raha hai".  Wall-clock age is the only signal that survives a restart.
RESTORE_MAX_AGE_FACTOR = 1.5  # allow 50% over the planned duration (pauses, breaks)
RESTORE_MAX_AGE_HOURS = 12.0  # hard cap, whatever the planned duration says


class StudyManager:
    """Owns the active Study Mode session lifecycle, state machine, intervals, and persistence."""

    CHECKPOINT_INTERVAL_S = 10.0

    def __init__(
        self,
        store: Optional[StudyStore] = None,
        clock: Optional[Clock] = None,
        bus: Optional[StudyEventBus] = None,
        policy: Optional[NudgePolicy] = None,
        classifier: Optional[StudyClassifier] = None,
        on_announce: Optional[Callable[[str, bool], None]] = None,
        on_enforce_action: Optional[Callable[[dict[str, Any]], None]] = None,
        auto_restore: bool = True,
        online_yt_lookup: bool = True,
    ) -> None:
        self.store = store or StudyStore()
        self.clock = clock or RealClock()
        self.bus = bus or StudyEventBus()
        self.policy = policy or NudgePolicy()
        self.classifier = classifier or StudyClassifier()
        self.on_announce = on_announce
        self.on_enforce_action = on_enforce_action
        self.online_yt_lookup = online_yt_lookup

        self.session_id: Optional[str] = None
        # Never None: callers read `study.state.value` for status text, and a
        # freshly built manager has no session yet, which used to raise
        # AttributeError.  SETUP is the honest "not started" value, and
        # `is_active` still requires a session_id so this cannot look active.
        self.state: StudyState = StudyState.SETUP
        self.cfg = StudyConfig()
        self.checkin: Optional[CheckInDialog] = None

        self.focus_interval_kind: str = "focus"  # "focus" | "away" | "distracted"
        self.current_segment_id: Optional[int] = None
        self.current_context: dict[str, Any] = {}

        # Live detector signal state
        self._sig_state: dict[str, Any] = {
            "process": "",
            "aumid": "",
            "hwnd": 0,
            "fullscreen_d3d": False,
            "domain": "",
            "video_id": "",
            "is_shorts": False,
            "channel": "",
            "audible": False,
            "media_app": "",
            "media_playing": False,
            "media_title": "",
            "is_typing": False,
            "idle_s": 999.0,
        }
        self._last_signal: Any = None
        self._last_classification: Classification = Classification(LABEL_NEUTRAL, "init", 1.0)
        self._distracted_since_mono: Optional[float] = None
        self._away_since_mono: Optional[float] = None
        self._away_paused_by_policy: bool = False
        self._last_nudged_context: dict[str, Any] = {}
        self._last_nudge_signal_type: str = "DISTRACTION"
        self._pending_yt_lookups: set[str] = set()
        self.user_speaking_or_mid_convo: bool = False
        self.session_started_mono: float = self.clock.monotonic()

        # Extras
        self.doubts: list[str] = []
        self.task_queue = SessionTaskQueue()
        self._awaiting_key_points: bool = False
        self._last_finished_goal: str = ""
        self.silent_pulses_count: int = 0
        self.voice_nudges_count: int = 0

        self.cycle_count: int = 0
        self.total_elapsed_s: float = 0.0
        self.block_elapsed_s: float = 0.0
        self.expected_pause_min: int = 0
        self.paper_study_until_mono: Optional[float] = None
        self.last_summary: Optional[dict[str, Any]] = None

        self._last_mono: float = self.clock.monotonic()
        self._last_wall: float = self.clock.wall()
        self._last_persist_mono: float = self._last_mono

        self.bus.subscribe(None, self.on_signal)

        if auto_restore:
            self.restore_active_session()

    @property
    def is_active(self) -> bool:
        return self.session_id is not None and self.state in _ACTIVE_STATES

    def _emit(self, msg: str, alert: bool = False) -> None:
        if self.on_announce and msg:
            self.on_announce(msg, alert)

    def _open_segment(self, kind: str, meta: dict[str, Any] | None = None) -> None:
        if not self.session_id:
            return
        self._close_segment()
        self.current_segment_id = self.store.start_segment(
            self.session_id, kind, self.clock.wall(), meta=meta
        )

    def _close_segment(self) -> None:
        if self.current_segment_id is not None:
            self.store.close_segment(self.current_segment_id, self.clock.wall())
            self.current_segment_id = None

    def _checkpoint_dict(self) -> dict[str, Any]:
        return {
            "cycle_count": self.cycle_count,
            "total_elapsed_s": round(self.total_elapsed_s, 2),
            "block_elapsed_s": round(self.block_elapsed_s, 2),
            "focus_interval_kind": self.focus_interval_kind,
            "expected_pause_min": self.expected_pause_min,
            "pomodoro_focus_min": self.cfg.pomodoro_focus_min,
            "pomodoro_break_min": self.cfg.pomodoro_break_min,
            "long_break_min": self.cfg.long_break_min,
            "long_break_every": self.cfg.long_break_every,
            "music_allowed": self.cfg.music_allowed,
            "allowed_items": self.cfg.allowed_items,
            "phone_away_asked": self.cfg.phone_away_asked,
            "phone_away_confirmed": self.cfg.phone_away_confirmed,
            "saved_wall": self.clock.wall(),
        }

    def _persist_checkpoint(self, force: bool = False) -> None:
        if not self.is_active or not self.session_id or not self.state:
            return
        now_m = self.clock.monotonic()
        if not force and (now_m - self._last_persist_mono) < self.CHECKPOINT_INTERVAL_S:
            return
        self._last_persist_mono = now_m
        self.store.update_session_checkpoint(
            session_id=self.session_id,
            state=self.state.value,
            planned_min=self.cfg.duration_min,
            goal=self.cfg.goal,
            strictness=self.cfg.strictness,
            paper_study=self.cfg.paper_study,
            checkpoint=self._checkpoint_dict(),
        )

    def restore_active_session(self) -> bool:
        row = self.store.get_active_session()
        if not row:
            return False

        # Phase 9: a session that outlived its planned duration by wall clock is
        # not "still running"; it is a session the app never got to close (crash,
        # shutdown, machine off).  Restoring it made Study Mode look permanently
        # on and refused every new session.  Close it honestly instead.
        if self._restored_session_is_stale(row):
            self._close_stale_session(row)
            return False

        self.session_id = row["id"]
        self.state = StudyState(row["state"])
        try:
            cp = json.loads(row.get("checkpoint_json") or "{}")
        except Exception:
            cp = {}
        self.cfg = StudyConfig(
            goal=row.get("goal", ""),
            duration_min=int(row.get("planned_min", 60)),
            pomodoro_focus_min=int(cp.get("pomodoro_focus_min", 50)),
            pomodoro_break_min=int(cp.get("pomodoro_break_min", 10)),
            long_break_min=int(cp.get("long_break_min", 20)),
            long_break_every=int(cp.get("long_break_every", 4)),
            strictness=row.get("strictness", "normal"),
            music_allowed=bool(cp.get("music_allowed", False)),
            paper_study=bool(row.get("paper_study", 0)),
            allowed_items=list(cp.get("allowed_items", [])),
            phone_away_asked=bool(cp.get("phone_away_asked", False)),
            phone_away_confirmed=cp.get("phone_away_confirmed"),
        )
        self.cycle_count = int(cp.get("cycle_count", 0))
        self.total_elapsed_s = float(cp.get("total_elapsed_s", 0.0))
        self.block_elapsed_s = float(cp.get("block_elapsed_s", 0.0))
        self.focus_interval_kind = str(cp.get("focus_interval_kind", "focus"))
        self.expected_pause_min = int(cp.get("expected_pause_min", 0))
        self._last_mono = self.clock.monotonic()
        self._last_wall = self.clock.wall()
        self._last_persist_mono = self._last_mono

        if self.state == StudyState.SETUP:
            self.checkin = CheckInDialog(self.cfg)
        else:
            # Close any unclosed segment from before crash/restart and open fresh segment
            segs = self.store.get_segments(self.session_id)
            if segs and float(segs[-1]["end"]) == 0.0:
                saved_wall = float(cp.get("saved_wall") or self.clock.wall())
                self.store.close_segment(segs[-1]["id"], saved_wall)
            seg_kind = self._segment_kind_for_state(self.state)
            if seg_kind:
                self._open_segment(seg_kind, meta={"reason": "restored"})
        self.store.log_event(self.session_id, self.clock.wall(), "session_restored", "info", {"kind": self.state.value})
        return True

    def _restored_session_is_stale(self, row: dict[str, Any]) -> bool:
        """True when the wall-clock age of a stored session exceeds what it planned.

        Only an age check can catch this, because ``tick()`` advances on
        ``monotonic()`` which resets when the machine restarts.  The checkpoint's
        tracked ``total_elapsed_s`` is kept as a secondary signal for the case
        where the clock is unreliable but the session clearly ran out of time.
        """
        try:
            started = float(row.get("started") or 0.0)
        except (TypeError, ValueError):
            return False
        if started <= 0.0:
            return False

        planned_min = int(row.get("planned_min") or 0)
        age_s = max(0.0, self.clock.wall() - started)

        if age_s > RESTORE_MAX_AGE_HOURS * 3600.0:
            return True
        if planned_min <= 0:
            # No planned duration means an open-ended session; only the hard cap applies.
            return False

        try:
            cp = json.loads(row.get("checkpoint_json") or "{}")
        except Exception:
            cp = {}
        if float(cp.get("total_elapsed_s") or 0.0) >= planned_min * 60.0:
            return True

        return age_s > (planned_min * 60.0 * RESTORE_MAX_AGE_FACTOR)

    def _close_stale_session(self, row: dict[str, Any]) -> None:
        """Close an abandoned stored session so it stops blocking new ones.

        Writes a real end time and a summary, exactly like a normal finish, so
        the user's study history stays truthful instead of losing the session.
        """
        sid = str(row.get("id") or "")
        if not sid:
            return
        now_w = self.clock.wall()
        try:
            self.session_id = sid
            self.state = StudyState(row["state"])
            try:
                self.cfg = StudyConfig(
                    goal=row.get("goal", ""),
                    duration_min=int(row.get("planned_min", 60)),
                )
            except Exception:
                pass
            # Close any segment left open by the abrupt shutdown.
            for seg in self.store.get_segments(sid):
                if float(seg.get("end") or 0.0) == 0.0:
                    self.store.close_segment(int(seg["id"]), now_w)
            segs = self.store.get_segments(sid)
            evs = self.store.get_events(sid)
            summary = compute_session_summary(segs, evs, fallback_end_wall=now_w)
            summary["goal"] = row.get("goal", "")
            summary["state"] = StudyState.COMPLETED.value
            summary["auto_closed"] = "stale_restore"
            self.store.finish_session(sid, StudyState.COMPLETED.value, now_w, summary)
            self.store.log_event(
                sid,
                now_w,
                "session_auto_closed",
                "info",
                {"reason": "stale_restore", "age_s": round(max(0.0, now_w - float(row.get("started") or now_w)))},
            )
        except Exception as exc:  # noqa: BLE001 - startup must not crash on a corrupt row
            LOG.warning(f"Could not auto-close stale study session {sid}: {exc}")
        finally:
            self.session_id = None
            self.current_segment_id = None
            self.checkin = None
            self.state = StudyState.COMPLETED

    def _segment_kind_for_state(self, state: StudyState) -> Optional[str]:
        if state == StudyState.FOCUS:
            return self.focus_interval_kind
        if state in (StudyState.SHORT_BREAK, StudyState.LONG_BREAK):
            return "break"
        if state == StudyState.PAUSED:
            return "paused"
        return None

    def start_session(
        self,
        goal: str = "",
        minutes: int = 0,
        utterance: str = "",
        interactive_checkin: bool = False,
    ) -> str:
        """Start a new Study Mode session (supports one-sentence start or SETUP dialog)."""
        if self.is_active:
            return f"Study session '{self.cfg.goal or 'study'}' pehle se chal raha hai ({self.state.value})."

        if utterance:
            cfg = parse_one_sentence_start(utterance)
            if goal:
                cfg.goal = goal.strip()
            if minutes > 0:
                cfg.duration_min = int(minutes)
            has_explicit_dur = minutes > 0 or bool(re.search(r"\d|ghant|min|hour|aadha|dedh", utterance.lower()))
        else:
            cfg = StudyConfig(goal=goal.strip(), duration_min=int(minutes) if minutes > 0 else 0)
            has_explicit_dur = int(minutes or 0) > 0

        self.cfg = cfg
        self.session_id = f"study_{uuid.uuid4().hex[:10]}"
        self.cycle_count = 0
        self.total_elapsed_s = 0.0
        self.block_elapsed_s = 0.0
        self.focus_interval_kind = "focus"
        self.expected_pause_min = 0
        self.paper_study_until_mono = None
        self._away_since_mono = None
        self._away_paused_by_policy = False
        self.doubts = []
        self.task_queue = SessionTaskQueue()
        self._awaiting_key_points = False
        self.silent_pulses_count = 0
        self.voice_nudges_count = 0
        self.last_summary = None
        self._last_mono = self.clock.monotonic()
        self._last_wall = self.clock.wall()
        self.session_started_mono = self._last_mono
        self._last_persist_mono = self._last_mono

        self.state = StudyState.SETUP
        self.store.create_session(
            session_id=self.session_id,
            goal=self.cfg.goal,
            planned_min=self.cfg.duration_min,
            strictness=self.cfg.strictness,
            paper_study=self.cfg.paper_study,
            started=self.clock.wall(),
            state=StudyState.SETUP.value,
            checkpoint=self._checkpoint_dict(),
        )
        self.store.log_event(self.session_id, self.clock.wall(), "session_started", "info")

        if self.cfg.goal and has_explicit_dur and not interactive_checkin:
            # One-sentence start: apply defaults and enter FOCUS immediately
            self._save_initial_rules_and_task()
            self._transition(StudyState.FOCUS, reason="one_sentence_start")
            start_focus_music_if_allowed(self.cfg.music_allowed)
            review_hint = get_due_reviews_hint(self.clock.wall())
            phone_q = ""
            if not self.cfg.phone_away_asked:
                self.cfg.phone_away_asked = True
                phone_q = " Waise phone door rakha hai?"
            return (
                f"Study mode ON! '{self.cfg.goal}' ke liye {self.cfg.duration_min} minute "
                f"({self.cfg.strictness}) shuru ho gaya.{review_hint}{phone_q}"
            )

        self.checkin = CheckInDialog(self.cfg, quick_mode=False)
        return f"Haan, study mode activate kar liya hai! {self.checkin.next_prompt()}"

    def _save_initial_rules_and_task(self) -> None:
        if not self.session_id:
            return
        if self.cfg.goal:
            self.store.add_study_task(self.session_id, self.cfg.goal, self.cfg.duration_min)
        for kind, val in self.cfg.allowed_rules:
            self.store.add_rule("session", kind, val, "allow", "user", session_id=self.session_id)

    def _transition(self, new_state: StudyState, reason: str = "", meta: dict[str, Any] | None = None) -> None:
        if not self.session_id:
            return
        old_state = self.state
        self._close_segment()
        self.state = new_state

        if new_state == StudyState.FOCUS:
            self.focus_interval_kind = "focus"
            if old_state in (StudyState.SHORT_BREAK, StudyState.LONG_BREAK, StudyState.SETUP):
                self.block_elapsed_s = 0.0
            self._open_segment("focus", meta=meta)
        elif new_state in (StudyState.SHORT_BREAK, StudyState.LONG_BREAK):
            self.block_elapsed_s = 0.0
            self._open_segment("break", meta=meta)
        elif new_state == StudyState.PAUSED:
            self._open_segment("paused", meta=meta)

        self.store.log_event(
            self.session_id,
            self.clock.wall(),
            "state_transition",
            "info",
            {"kind": new_state.value, "reason": reason},
        )
        self._persist_checkpoint(force=True)

    def record_focus_interval(self, kind: str, meta: dict[str, Any] | None = None) -> None:
        """Switch interval inside FOCUS ('focus' | 'away' | 'distracted') without changing state."""
        if not self.is_active or self.state != StudyState.FOCUS:
            return
        if kind not in ("focus", "away", "distracted"):
            return
        if meta:
            self.current_context.update(meta)
        if self.focus_interval_kind == kind:
            return
        self.focus_interval_kind = kind
        if kind == "distracted":
            self._distracted_since_mono = self.clock.monotonic()
            self._away_since_mono = None
        elif kind == "away":
            self._away_since_mono = self.clock.monotonic()
            self._distracted_since_mono = None
        else:
            self._distracted_since_mono = None
            self._away_since_mono = None
        self._open_segment(kind, meta=meta)
        self.store.log_event(
            self.session_id,
            self.clock.wall(),
            f"interval_{kind}",
            "info",
            meta,
        )
        self._persist_checkpoint(force=True)

    def on_signal(self, signal: Any) -> None:
        """Consume detector events from StudyEventBus, classify, and update FOCUS intervals."""
        self._last_signal = signal
        if isinstance(signal, ForegroundChanged):
            self._sig_state["process"] = (signal.process or "").lower()
            self._sig_state["aumid"] = signal.aumid or ""
            self._sig_state["hwnd"] = int(signal.hwnd or 0)
            self._sig_state["fullscreen_d3d"] = bool(signal.fullscreen_d3d)
            # Clear browser tab state if foreground switched away from browser
            if self._sig_state["process"] not in ("brave.exe", "chrome.exe", "msedge.exe", "firefox.exe"):
                self._sig_state["domain"] = ""
                self._sig_state["video_id"] = ""
                self._sig_state["is_shorts"] = False
                self._sig_state["channel"] = ""
        elif isinstance(signal, TabChanged):
            self._sig_state["domain"] = (signal.domain or "").lower()
            self._sig_state["video_id"] = signal.video_id or ""
            self._sig_state["is_shorts"] = bool(signal.is_shorts)
            self._sig_state["channel"] = signal.channel or ""
            self._sig_state["audible"] = bool(signal.audible)
        elif isinstance(signal, MediaChanged):
            self._sig_state["media_app"] = signal.app or ""
            self._sig_state["media_playing"] = bool(signal.is_playing)
            self._sig_state["media_title"] = signal.title or ""
        elif isinstance(signal, InputIdle):
            self._sig_state["idle_s"] = float(signal.idle_s)
            self._sig_state["is_typing"] = bool(signal.is_typing)
        elif isinstance(signal, VisionSignal):
            if not self.is_active:
                return
            if signal.kind == "present" and self.state == StudyState.PAUSED and self._away_paused_by_policy:
                self._away_paused_by_policy = False
                self._away_since_mono = None
                self.resume()
                self._emit("Welcome back! Study session resume ho gaya hai.", False)
                return
            if self.state != StudyState.FOCUS:
                return
            if signal.kind == "away":
                self.record_focus_interval("away", {"reason": "vision_away"})
                return
            if signal.kind == "present" and self.focus_interval_kind == "away":
                self.record_focus_interval("focus", {"reason": "vision_present"})
                return
            if signal.kind in ("drowsy", "phone"):
                sig_name = "DROWSY" if signal.kind == "drowsy" else "PHONE"
                if sig_name == "DROWSY" and self.session_id:
                    self.store.log_event(self.session_id, self.clock.wall(), "drowsy", "info")
                self._evaluate_vision_policy(sig_name, signal)
                return
            if signal.kind == "looking_down":
                if self.session_id:
                    self.store.log_event(self.session_id, self.clock.wall(), "looking_down", "info")
                return
            return

        if not self.is_active or self.state != StudyState.FOCUS:
            return
        self._reclassify_and_update_interval()

    def _reclassify_and_update_interval(self) -> None:
        if not self.session_id or self.state != StudyState.FOCUS:
            return
        rules = self.store.list_rules(self.session_id)
        vid = self._sig_state.get("video_id", "")
        cls = self.classifier.classify(
            process=self._sig_state["process"],
            aumid=self._sig_state["aumid"],
            domain=self._sig_state["domain"],
            video_id=vid,
            is_shorts=self._sig_state["is_shorts"],
            channel=self._sig_state["channel"],
            fullscreen_d3d=self._sig_state["fullscreen_d3d"],
            music_allowed=self.cfg.music_allowed,
            is_typing=self._sig_state["is_typing"],
            media_title=self._sig_state["media_title"],
            media_playing=self._sig_state["media_playing"],
            goal=self.cfg.goal,
            rules=rules,
            allow_llm=True,
        )
        self._last_classification = cls

        if cls.label == LABEL_PENDING:
            if vid and self.online_yt_lookup and vid not in self._pending_yt_lookups:
                self._pending_yt_lookups.add(vid)
                fetch_youtube_metadata_async(vid, self._on_yt_meta_ready)
            return

        if cls.label == LABEL_DISTRACTION:
            meta = dict(cls.meta)
            meta["label"] = LABEL_DISTRACTION
            meta["reason"] = cls.reason
            meta["cause"] = meta.get("channel") or meta.get("domain") or meta.get("process") or cls.reason
            self.record_focus_interval("distracted", meta=meta)
            self._evaluate_nudge_policy()
        else:
            if self.focus_interval_kind == "distracted":
                self.record_focus_interval("focus", {"reason": cls.reason, "label": cls.label})

    def _on_yt_meta_ready(self, video_id: str, meta: Optional[dict[str, Any]]) -> None:
        self._pending_yt_lookups.discard(video_id)
        if meta and self._sig_state.get("video_id") == video_id:
            self._sig_state["channel"] = meta.get("channel", "")
            self._reclassify_and_update_interval()

    def _base_policy_ctx(self, sig_type: str) -> dict[str, Any]:
        now_m = self.clock.monotonic()
        return {
            "signal_type": sig_type,
            "study_state": self.state.value if self.state else "IDLE",
            "session_elapsed_s": max(0.0, now_m - self.session_started_mono),
            "now_mono": now_m,
            "idle_s": self._sig_state.get("idle_s", 999.0),
            "is_typing": self._sig_state.get("is_typing", False),
            "fullscreen_d3d": self._sig_state.get("fullscreen_d3d", False),
            "meeting_active": "meet.google.com" in (self._sig_state.get("domain") or ""),
            "user_speaking_or_mid_convo": self.user_speaking_or_mid_convo,
            "strictness": self.cfg.strictness,
            "goal": self.cfg.goal,
            "hwnd": self._sig_state.get("hwnd", 0),
            "domain": self._sig_state.get("domain", ""),
            "channel": self._sig_state.get("channel", ""),
            "process": self._sig_state.get("process", ""),
            "video_id": self._sig_state.get("video_id", ""),
        }

    def _apply_policy_action(self, action: Any, ctx: dict[str, Any]) -> None:
        if action.kind == ActionKind.NONE:
            return
        if action.kind == ActionKind.SILENT_PULSE:
            self.silent_pulses_count += 1
            return
        if action.kind == ActionKind.PAUSE_TIMER:
            self._away_paused_by_policy = True
            self.pause(reason="away_over_2min")
            return
        if action.kind == ActionKind.NUDGE:
            self.voice_nudges_count += 1
            self._last_nudge_signal_type = action.signal_type or "DISTRACTION"
            self._last_nudged_context = dict(ctx)
            if self.session_id:
                self.store.log_event(
                    self.session_id,
                    self.clock.wall(),
                    "nudge",
                    "nudge",
                    {"cause": ctx.get("cause", ""), "domain": ctx.get("domain", ""), "process": ctx.get("process", ""), "channel": ctx.get("channel", "")},
                )
            self._emit(action.message, True)
            if action.enforce == "pause_or_minimize" and self.on_enforce_action is not None:
                self.on_enforce_action(ctx)

    def _evaluate_vision_policy(self, sig_name: str, signal: Any) -> None:
        ctx = self._base_policy_ctx(sig_name)
        if sig_name == "PHONE":
            ctx["label"] = LABEL_DISTRACTION
            ctx["distracted_dwell_s"] = self.policy.dwell_for(self.cfg.strictness, "PHONE")
            ctx["cause"] = "phone"
        action = self.policy.decide(signal, ctx)
        self._apply_policy_action(action, ctx)

    def _evaluate_away_policy(self) -> None:
        if self._away_since_mono is None:
            return
        ctx = self._base_policy_ctx("AWAY")
        ctx["away_s"] = max(0.0, self.clock.monotonic() - self._away_since_mono)
        action = self.policy.decide(self._last_signal, ctx)
        self._apply_policy_action(action, ctx)

    def _evaluate_nudge_policy(self) -> None:
        if not self.is_active or self.state != StudyState.FOCUS or self.focus_interval_kind != "distracted":
            return
        if self._distracted_since_mono is None:
            return
        dwell_s = max(0.0, self.clock.monotonic() - self._distracted_since_mono)
        ctx = self._base_policy_ctx("DISTRACTION")
        ctx["label"] = self._last_classification.label
        ctx["distracted_dwell_s"] = dwell_s
        ctx["cause"] = self.current_context.get("cause") or self.current_context.get("domain") or self.current_context.get("process") or "distraction"
        action = self.policy.decide(self._last_signal, ctx)
        self._apply_policy_action(action, ctx)

    def tick(self) -> None:
        """Advance timers using monotonic clock + wall-clock sleep/hibernate cross-check."""
        now_m = self.clock.monotonic()
        now_w = self.clock.wall()
        dt_mono = max(0.0, now_m - self._last_mono)
        dt_wall = max(0.0, now_w - self._last_wall)
        self._last_mono = now_m
        self._last_wall = now_w

        if not self.is_active or self.state in (StudyState.SETUP, StudyState.PAUSED):
            return

        # Cross-check monotonic vs wall-clock for sleep/hibernate drift
        if (dt_wall - dt_mono) > 15.0 and self.session_id:
            self.store.log_event(
                self.session_id,
                now_w,
                "sleep_hibernate_detected",
                "info",
                {"reason": f"wall_drift_{int(dt_wall - dt_mono)}s"},
            )

        dt = dt_mono
        self.block_elapsed_s += dt

        if self.state == StudyState.FOCUS:
            if self.paper_study_until_mono is not None and now_m >= self.paper_study_until_mono:
                self.cfg.paper_study = False
                self.paper_study_until_mono = None
            self.total_elapsed_s += dt
            if self.focus_interval_kind == "distracted":
                self._evaluate_nudge_policy()
            elif self.focus_interval_kind == "away":
                self._evaluate_away_policy()
                if self.state == StudyState.PAUSED:
                    return
            if self.total_elapsed_s >= (self.cfg.duration_min * 60.0):
                self.complete_session()
                return
            if self.cfg.pomodoro_break_min > 0 and self.block_elapsed_s >= (self.cfg.pomodoro_focus_min * 60.0):
                self.cycle_count += 1
                if self.cycle_count % self.cfg.long_break_every == 0:
                    self._transition(StudyState.LONG_BREAK, reason="pomodoro_cycle", meta={"cycle": self.cycle_count})
                    self._emit(BreakCoach.start_message(self.cfg.long_break_min), False)
                else:
                    self._transition(StudyState.SHORT_BREAK, reason="pomodoro_cycle", meta={"cycle": self.cycle_count})
                    self._emit(BreakCoach.start_message(self.cfg.pomodoro_break_min), False)
                return

        elif self.state == StudyState.SHORT_BREAK:
            if self.block_elapsed_s >= (self.cfg.pomodoro_break_min * 60.0):
                self._transition(StudyState.FOCUS, reason="short_break_done")
                self._emit(BreakCoach.end_message(), False)
                return

        elif self.state == StudyState.LONG_BREAK:
            if self.block_elapsed_s >= (self.cfg.long_break_min * 60.0):
                self._transition(StudyState.FOCUS, reason="long_break_done")
                self._emit(BreakCoach.end_message(), False)
                return

        self._persist_checkpoint(force=False)

    def pause(self, reason: str = "user", expected_min: int = 0) -> str:
        if not self.is_active or self.state == StudyState.PAUSED:
            return "Session abhi pause karne ki sthiti mein nahi hai."
        self.expected_pause_min = int(expected_min)
        self._transition(StudyState.PAUSED, reason=reason, meta={"reason": reason, "expected_min": expected_min})
        if expected_min > 0:
            return f"Theek hai, session {expected_min} minute ke liye pause kar diya hai ({reason}). Wapas aake resume bolna."
        return "Session pause kar diya hai. Wapas aake resume bolna."

    def resume(self) -> str:
        if not self.is_active or self.state != StudyState.PAUSED:
            return "Session paused nahi hai."
        self.expected_pause_min = 0
        self._transition(StudyState.FOCUS, reason="resumed")
        return "Welcome back! Study session resume ho gaya hai."

    def request_break(self) -> str:
        if not self.is_active or self.state != StudyState.FOCUS:
            return "Abhi break sirf FOCUS ke dauran le sakte hain."
        self.cycle_count += 1
        if self.cycle_count % self.cfg.long_break_every == 0:
            self._transition(StudyState.LONG_BREAK, reason="user_requested")
            return f"Theek hai, {self.cfg.long_break_min} minute ka long break shuru!"
        brk = max(5, self.cfg.pomodoro_break_min or 5)
        self._transition(StudyState.SHORT_BREAK, reason="user_requested")
        return f"Theek hai, {brk} minute ka short break le lo."

    def skip_break(self) -> str:
        if not self.is_active or self.state not in (StudyState.SHORT_BREAK, StudyState.LONG_BREAK):
            return "Abhi koi break chal nahi raha hai."
        self._transition(StudyState.FOCUS, reason="skip_break")
        return "Break skip kar diya! Chalo focus shuru karte hain."

    def extend(self, minutes: int) -> str:
        if not self.is_active or minutes <= 0:
            return "Extend karne ke liye valid minutes batao."
        self.cfg.duration_min += int(minutes)
        if self.session_id:
            self.store.log_event(self.session_id, self.clock.wall(), "extended", "info", {"expected_min": minutes})
        self._persist_checkpoint(force=True)
        return f"Session {minutes} minute badha diya hai! Total planned ab {self.cfg.duration_min} minute hai."

    def mark_false_positive(self) -> str:
        if not self.session_id:
            return "Koi active session nahi hai."
        ok = self.store.mark_last_alert_false_positive(self.session_id)
        updated = self.policy.record_false_positive(self._last_nudge_signal_type, self.clock.monotonic())
        if self.state == StudyState.FOCUS and self.focus_interval_kind == "distracted":
            self.record_focus_interval("focus", {"reason": "false_positive"})
        if ok:
            return f"Sorry! Last alert ko false positive mark kar diya aur threshold badha diya: {updated}"
        return f"Threshold adjust kar diya: {updated}"

    def allow_current_context(self) -> str:
        if not self.session_id:
            return "Koi active session nahi hai."
        ctx = dict(self.current_context or {})
        nudged = dict(self._last_nudged_context or {})
        after_nudge = bool(nudged)
        for k, v in nudged.items():
            if v and not ctx.get(k):
                ctx[k] = v

        source = "learned" if after_nudge else "user"
        scope = "global" if after_nudge and (ctx.get("channel") or ctx.get("domain")) else "session"
        added: list[str] = []
        # Prefer channel (on YouTube) OR domain (on non-YouTube sites) when learning from a nudge
        if after_nudge and ctx.get("channel"):
            preferred: tuple[str, ...] = ("channel",)
        elif after_nudge and ctx.get("domain"):
            preferred = ("domain",)
        else:
            preferred = ("domain", "channel", "process", "aumid", "video_id")
        for kind in preferred:
            val = ctx.get(kind)
            if val:
                self.store.add_rule(scope, kind, str(val), "allow", source, session_id=self.session_id)
                added.append(f"{kind}:{val}")
        if not added:
            return "Abhi koi active app ya site context nahi mila allow karne ke liye."
        self._last_nudged_context = {}
        if self.state == StudyState.FOCUS and self.focus_interval_kind == "distracted":
            self.record_focus_interval("focus", {"reason": "user_allowed"})
        return f"Samajh gayi, isko study ke liye allowlist mein daal diya: {', '.join(added)}."

    def complete_session(self) -> dict[str, Any]:
        return self._finish(StudyState.COMPLETED)

    def abort_session(self) -> dict[str, Any]:
        return self._finish(StudyState.ABORTED)

    def _finish(self, final_state: StudyState) -> dict[str, Any]:
        if not self.session_id:
            return {}
        sid = self.session_id
        self._close_segment()
        self.state = final_state
        now_w = self.clock.wall()
        segs = self.store.get_segments(sid)
        evs = self.store.get_events(sid)
        summary = compute_session_summary(segs, evs, fallback_end_wall=now_w)
        summary["goal"] = self.cfg.goal
        summary["state"] = final_state.value
        summary["doubts"] = list(self.doubts)
        self.store.finish_session(sid, final_state.value, now_w, summary)
        self.last_summary = summary
        spoken = format_spoken_summary(summary, goal=self.cfg.goal)
        if self.doubts:
            spoken += f" Noted doubts ({len(self.doubts)}): {'; '.join(self.doubts)}."
        self._last_finished_goal = self.cfg.goal
        self._awaiting_key_points = True
        spoken += " Aaj ke 3 key points kya padhe?"
        self._emit(spoken, False)
        self.session_id = None
        self.checkin = None
        return summary

    def handle_utterance(self, utterance: str) -> Optional[str]:
        """Deterministic voice command & check-in handler (no LLM on hot path)."""
        norm = normalize_hinglish(utterance)
        if not norm:
            return None

        if self._awaiting_key_points and not self.is_active:
            self._awaiting_key_points = False
            return save_key_points_for_review(self._last_finished_goal, utterance, self.clock.wall())

        if not self.is_active:
            return None

        if self.state == StudyState.SETUP and self.checkin is not None:
            done, reply = self.checkin.consume(utterance)
            if done:
                self._save_initial_rules_and_task()
                self._transition(StudyState.FOCUS, reason="checkin_complete")
                start_focus_music_if_allowed(self.cfg.music_allowed)
            else:
                self._persist_checkpoint(force=True)
            return reply

        if "chhod do" in norm or "snooze" in norm:
            mins = parse_duration_minutes(norm) or 10
            self.policy.snooze_all(self.clock.monotonic(), mins)
            return f"Theek hai, {mins} minute ke liye nudges snooze kar diye hain."

        if "doubt note" in norm or "ye doubt" in norm:
            doubt_txt = re.sub(r".*?(?:doubt note kar lo|ye doubt note kar lo|doubt)", "", utterance, flags=re.IGNORECASE).strip() or utterance.strip()
            self.doubts.append(doubt_txt)
            return f"Doubt note kar liya: '{doubt_txt}'. Session summary mein yaad dilaungi."

        if "agla task" in norm:
            rest = re.sub(r".*?agla task", "", norm).strip()
            if rest:
                return self.task_queue.add_task(rest)
            return self.task_queue.next_task()

        if "ab tak kitna padha" in norm or "kitna padha" in norm:
            return self.task_queue.progress_text(self.total_elapsed_s / 60.0)

        if "ye galat tha" in norm or "galat tha" in norm or "false alert" in norm:
            return self.mark_false_positive()

        if "ye study ke liye hai" in norm or "study ke liye hai" in norm or "padhai ke liye hai" in norm:
            return self.allow_current_context()

        if any(k in norm for k in ("book padh raha", "kitaab padh raha", "notebook", "paper study")):
            self.cfg.paper_study = True
            self.paper_study_until_mono = self.clock.monotonic() + (20 * 60.0)
            if self.session_id:
                self.store.log_event(self.session_id, self.clock.wall(), "paper_study_enabled", "info", {"expected_min": 20})
            return "Theek hai, 20 minute ke liye paper study mode on kar diya hai. Sirf phone dikhne par bolungi!"

        if "bathroom" in norm or "washroom" in norm:
            mins = parse_duration_minutes(norm) or 5
            return self.pause(reason="bathroom", expected_min=mins)

        if "break chahiye" in norm or "take a break" in norm:
            return self.request_break()

        if "skip break" in norm or "break skip" in norm:
            return self.skip_break()

        if any(k in norm for k in ("extend", "badha do", "aur padhna")):
            mins = parse_duration_minutes(norm)
            if mins and mins > 0:
                return self.extend(mins)

        if norm in ("pause", "ruko", "roko", "pause study") or re.search(r"\bpause\b", norm):
            return self.pause(reason="user")

        if norm in ("resume", "wapas", "shuru", "resume study") or re.search(r"\bresume\b", norm):
            return self.resume()

        return None
