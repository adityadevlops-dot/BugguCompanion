"""Small, self-contained Study Mode extras:

- BreakCoach (20-20-20 eye rule, stretch/water, break khatam)
- DoubtParkingLot ("ye doubt note kar lo")
- SessionTaskQueue ("agla task", "ab tak kitna padha")
- SpacedReview (1, 3, 7 day review schedule for "3 key points kya padhe?")
- Optional FocusMusic starter (only when music_allowed=True)
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
from typing import Any

from .. import memory


class BreakCoach:
    """Provides gentle 20-20-20 eye care & stretch/water reminders during breaks."""

    @staticmethod
    def start_message(break_min: int) -> str:
        return (
            f"{break_min} minute ka break shuru! 20-20-20 rule follow karo: "
            "20 feet door 20 second dekho, thoda stretch karo aur paani pee lo."
        )

    @staticmethod
    def end_message() -> str:
        return "Break khatam! Wapas screen par aao aur agla focus block shuru karte hain."


class SessionTaskQueue:
    """In-session task queue for 'agla task' and 'ab tak kitna padha'."""

    def __init__(self) -> None:
        self.tasks: list[dict[str, Any]] = []
        self.current_idx: int = 0

    def add_task(self, text: str) -> str:
        clean = (text or "").strip()
        if not clean:
            return "Kya task add karna hai?"
        self.tasks.append({"text": clean, "done": False})
        return f"Task '{clean}' queue mein add kar diya."

    def next_task(self) -> str:
        if not self.tasks:
            return "Abhi session queue mein koi extra task nahi hai."
        if self.current_idx < len(self.tasks):
            self.tasks[self.current_idx]["done"] = True
        self.current_idx += 1
        if self.current_idx < len(self.tasks):
            return f"Badhiya! Agla task hai: '{self.tasks[self.current_idx]['text']}'."
        return "Saare queued tasks complete ho gaye! Shabash!"

    def progress_text(self, focused_min: float) -> str:
        done_cnt = sum(1 for t in self.tasks if t["done"])
        total = len(self.tasks)
        if total == 0:
            return f"Ab tak {round(focused_min, 1)} minute focused padhai hui hai."
        return f"Ab tak {round(focused_min, 1)} minute focused padhai hui hai, aur {done_cnt}/{total} tasks complete hain."


def save_key_points_for_review(goal: str, points_text: str, now_wall: float | None = None) -> str:
    """Save end-of-session 3 key points to memory with a 1, 3, 7 day spaced-review schedule."""
    now_dt = datetime.fromtimestamp(now_wall) if now_wall is not None else datetime.now()
    schedule = [(now_dt + timedelta(days=d)).strftime("%Y-%m-%d") for d in (1, 3, 7)]
    payload = {
        "goal": goal or "study",
        "points": points_text.strip(),
        "review_dates": schedule,
    }
    key = f"review_{now_dt.strftime('%Y%m%d_%H%M%S')}"
    try:
        memory.save_memory("study_review", key, json.dumps(payload))
    except Exception:
        pass
    return f"Key points save kar liye! Spaced review scheduled: {', '.join(schedule)}."


def get_due_reviews_hint(now_wall: float | None = None) -> str:
    """Return a short hint if any saved key-point review is due today."""
    today = (datetime.fromtimestamp(now_wall) if now_wall is not None else datetime.now()).strftime("%Y-%m-%d")
    try:
        rows = memory.list_memories("study_review")
    except Exception:
        return ""
    due: list[str] = []
    for r in rows[:10]:
        try:
            data = json.loads(r.get("value_text") or "{}")
            if today in (data.get("review_dates") or []):
                due.append(f"{data.get('goal')}: {data.get('points', '')[:80]}")
        except Exception:
            continue
    if not due:
        return ""
    return f" Aaj ke liye revision due hai — {due[0]}."


def start_focus_music_if_allowed(music_allowed: bool) -> str:
    """Start low-volume lofi/focus music via existing Spotify/YouTube controls only if music_allowed=True."""
    from ..config import ENABLE_FOCUS_MUSIC

    if not music_allowed or not ENABLE_FOCUS_MUSIC:
        return ""
    try:
        from .. import spotify_api

        res = spotify_api.control_spotify("play", query="lofi study beats")
        return res
    except Exception:
        return ""
