"""Autonomous background loop for proactive task reminders and distraction alerts."""

import threading
import time
from datetime import datetime
from typing import Callable, Optional

import pygetwindow as gw

from . import ext_bridge, memory, smtc
from .study import (
    ForegroundChanged,
    InputIdle,
    MediaChanged,
    NudgePolicy,
    SMTCEventMonitor,
    StudyManager,
    TabChanged,
    WinEventMonitor,
    minimize_window_safe,
)
from .config import (
    DISTRACTION_APPS,
    REMINDER_CHECK_INTERVAL_SEC,
    STUDY_STRICT_ENFORCE_ACTION,
    TASK_NUDGE_INTERVAL_MIN,
    USER_NAME,
)

_STUDY_DISTRACTIONS = tuple(set(DISTRACTION_APPS) | {"youtube", "netflix", "hotstar", "prime video", "instagram", "reels", "netmirror", "movie", "trailer", "gaming", "valorant", "steam"})


class ProactiveEngine:
    """Periodically checks tasks, study timer, and active windows/media to nudge the user autonomously."""

    def __init__(
        self,
        on_proactive_message: Callable[[str], None],
        is_user_present: Callable[[], bool],
        on_study_ended: Optional[Callable[[], None]] = None,
        on_vision_context: Optional[Callable[[bool, bool], None]] = None,
    ) -> None:
        self.on_proactive_message = on_proactive_message
        self.is_user_present = is_user_present
        self.on_study_ended = on_study_ended
        self.on_vision_context = on_vision_context
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._last_distraction_nudge = 0.0
        self.study = StudyManager(
            policy=NudgePolicy(strict_enforce_enabled=STUDY_STRICT_ENFORCE_ACTION),
            on_announce=lambda msg, _alert: self.on_proactive_message(msg),
            on_enforce_action=self._enforce_strict_action,
            auto_restore=True,
        )
        self._win_events = WinEventMonitor(on_foreground=self._on_win_foreground)
        self._smtc_events = SMTCEventMonitor(on_media_changed=self._on_smtc_media)
        ext_bridge.register_event_handler(self._on_ext_tab_event)

    def _on_win_foreground(self, info: dict) -> None:
        if not self.study.is_active:
            return
        idle_s = float(info.get("idle_s", 0.0))
        self.study.bus.publish(InputIdle(idle_s=idle_s, is_typing=idle_s < 4.0))
        self.study.bus.publish(
            ForegroundChanged(
                process=info.get("process", ""),
                aumid=info.get("aumid", ""),
                hwnd=int(info.get("hwnd", 0)),
                fullscreen_d3d=bool(info.get("fullscreen_d3d", False)),
            )
        )
        # Fallback when MV3 extension is not connected: infer domain from browser title in-memory only (never persisted)
        proc = (info.get("process") or "").lower()
        if proc in ("brave.exe", "chrome.exe", "msedge.exe", "firefox.exe") and not ext_bridge.is_connected():
            t_low = (info.get("title") or "").lower()
            if "youtube" in t_low:
                self.study.bus.publish(TabChanged(domain="youtube.com", is_shorts=("shorts" in t_low)))
            elif "instagram" in t_low:
                self.study.bus.publish(TabChanged(domain="instagram.com"))
            elif "netflix" in t_low:
                self.study.bus.publish(TabChanged(domain="netflix.com"))
            elif "hotstar" in t_low:
                self.study.bus.publish(TabChanged(domain="hotstar.com"))
            elif "prime video" in t_low:
                self.study.bus.publish(TabChanged(domain="primevideo.com"))
            elif "meet.google.com" in t_low or "google meet" in t_low:
                self.study.bus.publish(TabChanged(domain="meet.google.com"))

    def _on_smtc_media(self, media: dict) -> None:
        if not self.study.is_active:
            return
        self.study.bus.publish(
            MediaChanged(
                app=media.get("app", ""),
                is_playing=bool(media.get("is_playing", False)),
                title=media.get("title", ""),
            )
        )

    def _on_ext_tab_event(self, ev: dict) -> None:
        if not self.study.is_active:
            return
        if self.on_vision_context:
            self.on_vision_context(self.study.cfg.paper_study, ev.get("domain", "").endswith("meet.google.com"))
        self.study.bus.publish(
            TabChanged(
                domain=ev.get("domain", ""),
                video_id=ev.get("videoId", ""),
                category=ev.get("category", ""),
                is_shorts=bool(ev.get("isShorts", False)),
                audible=bool(ev.get("audible", False)),
            )
        )

    def _enforce_strict_action(self, ctx: dict) -> None:
        """Reversible strict-mode action: pause video via extension or minimize window."""
        dom = (ctx.get("domain") or "").lower()
        if "meet.google.com" in dom:
            return
        if "youtube.com" in dom and ext_bridge.is_connected():
            res = ext_bridge.send_command("pause", {"site": "youtube"}, timeout=2.0)
            if res.get("ok"):
                return
        hwnd = int(ctx.get("hwnd") or 0)
        if hwnd:
            minimize_window_safe(hwnd)

    @property
    def study_active(self) -> bool:
        return self.study.is_active

    @property
    def study_task(self) -> str:
        return self.study.cfg.goal

    def start_study_session(self, task: str = "", minutes: int = 0) -> str:
        return self.study.start_session(goal=task, minutes=minutes)

    def stop_study_session(self) -> dict:
        return self.study.abort_session()

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._win_events.start()
        self._smtc_events.start()
        ext_bridge.set_study_active(self.study_active)
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        self._win_events.stop()
        self._smtc_events.stop()
        ext_bridge.set_study_active(False)

    def _loop(self) -> None:
        last_study = None
        while self._running:
            try:
                cur_study = self.study_active
                if cur_study != last_study:
                    if last_study is True and not cur_study and self.on_study_ended:
                        self.on_study_ended()
                    last_study = cur_study
                    ext_bridge.set_study_active(cur_study)
                if cur_study and self.on_vision_context:
                    self.on_vision_context(self.study.cfg.paper_study, "meet.google.com" in (self.study._sig_state.get("domain") or ""))
                self._check_study_timer()
                self._check_tasks()
                if not cur_study:
                    self._check_distractions()
            except Exception:
                pass
            wait_sec = 5 if self.study_active else REMINDER_CHECK_INTERVAL_SEC
            for _ in range(wait_sec):
                if not self._running:
                    break
                time.sleep(1)

    def _check_study_timer(self) -> None:
        self.study.tick()

    def _check_tasks(self) -> None:
        if not self.is_user_present():
            return
        pending = memory.list_tasks("pending")
        if not pending:
            return

        now = datetime.now()
        for task in pending[:3]:
            last_str = task.get("last_reminded_at") or task.get("created_at")
            try:
                last_dt = datetime.fromisoformat(last_str)
            except Exception:
                continue
            mins_passed = (now - last_dt).total_seconds() / 60.0
            if mins_passed >= TASK_NUDGE_INTERVAL_MIN:
                memory.mark_task_reminded(task["id"])
                self.on_proactive_message(
                    f"Hey {USER_NAME}! Yaad dila rahi hoon — tera task '{task['title']}' abhi pending hai. Chalo isko complete karte hain!"
                )
                break

    def _check_distractions(self) -> None:
        now = time.time()
        cooldown = 45 if self.study_active else 900
        if (now - self._last_distraction_nudge) < cooldown:
            return

        pending = memory.list_tasks("pending")
        if not self.study_active and not pending:
            return

        try:
            title = (gw.getActiveWindowTitle() or "").lower()
        except Exception:
            title = ""
        try:
            media = smtc.get_now_playing()
            media_title = (media.get("title") or "").lower() if media.get("is_playing") else ""
        except Exception:
            media_title = ""

        combined = f"{title} {media_title}".strip()
        if not combined:
            return

        if self.study_active:
            task_low = (self.study_task or "").lower()
            allow_yt = any(k in task_low for k in ("youtube", "lecture", "tutorial", "course"))
            for app in _STUDY_DISTRACTIONS:
                if app in combined:
                    if app == "youtube" and allow_yt and not any(m in combined for m in ("movie", "song", "official video", "trailer", "shorts")):
                        continue
                    self._last_distraction_nudge = now
                    t_label = self.study_task or (pending[0]["title"] if pending else "padhai")
                    self.on_proactive_message(
                        f"Oye {USER_NAME}! Study mode on hai — {app} band karo aur apne '{t_label}' par focus karo!"
                    )
                    return
        elif any(app in title for app in DISTRACTION_APPS):
            self._last_distraction_nudge = now
            self.on_proactive_message(
                f"Oye {USER_NAME}! Tera '{pending[0]['title']}' pending hai aur tu abhi entertainment khol ke baitha hai. Pehle kaam finish karein?"
            )
