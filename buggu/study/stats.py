"""End-of-session summary and transparent Focus Score computation."""

from __future__ import annotations

from collections import Counter
import json
from typing import Any


def compute_session_summary(
    segments: list[dict[str, Any]],
    events: list[dict[str, Any]],
    fallback_end_wall: float = 0.0,
) -> dict[str, Any]:
    """Compute transparent study summary from persisted segments and events.

    Focus score = focused_s / (focused_s + distracted_s + away_during_focus_s)
    """
    focused_s = 0.0
    distracted_s = 0.0
    away_during_focus_s = 0.0
    break_s = 0.0
    paused_s = 0.0
    longest_focus_streak_s = 0.0
    distraction_causes: Counter[str] = Counter()

    for seg in segments:
        kind = seg.get("kind", "")
        start = float(seg.get("start", 0.0))
        end = float(seg.get("end", 0.0)) or fallback_end_wall
        dur = max(0.0, end - start)
        if kind == "focus":
            focused_s += dur
            if dur > longest_focus_streak_s:
                longest_focus_streak_s = dur
        elif kind == "distracted":
            distracted_s += dur
            try:
                meta = json.loads(seg.get("meta_json") or "{}")
            except Exception:
                meta = {}
            cause = meta.get("domain") or meta.get("process") or meta.get("cause") or "unknown"
            distraction_causes[str(cause)] += dur
        elif kind == "away":
            away_during_focus_s += dur
        elif kind == "break":
            break_s += dur
        elif kind == "paused":
            paused_s += dur

    drowsy_events = 0
    nudges_count = 0
    for ev in events:
        etype = ev.get("type", "")
        sev = ev.get("severity", "")
        if etype == "drowsy":
            drowsy_events += 1
        if sev in ("nudge", "alert") or etype == "nudge":
            nudges_count += 1

    denom = focused_s + distracted_s + away_during_focus_s
    focus_score_pct = round((focused_s / denom) * 100.0, 1) if denom > 0 else 100.0

    top_causes = [
        {"cause": cause, "minutes": round(sec / 60.0, 1)}
        for cause, sec in distraction_causes.most_common(3)
    ]

    return {
        "focused_minutes": round(focused_s / 60.0, 1),
        "longest_unbroken_focus_streak_min": round(longest_focus_streak_s / 60.0, 1),
        "distracted_minutes": round(distracted_s / 60.0, 1),
        "top_distraction_causes": top_causes,
        "away_minutes": round(away_during_focus_s / 60.0, 1),
        "break_minutes": round(break_s / 60.0, 1),
        "paused_minutes": round(paused_s / 60.0, 1),
        "drowsy_events": drowsy_events,
        "nudges_count": nudges_count,
        "focus_score_pct": focus_score_pct,
        "components": {
            "focused_s": round(focused_s, 1),
            "distracted_s": round(distracted_s, 1),
            "away_during_focus_s": round(away_during_focus_s, 1),
        },
    }


def format_spoken_summary(summary: dict[str, Any], goal: str = "") -> str:
    """Short Hinglish spoken summary of the completed/aborted study session."""
    score = summary.get("focus_score_pct", 0.0)
    focused = summary.get("focused_minutes", 0.0)
    streak = summary.get("longest_unbroken_focus_streak_min", 0.0)
    dist = summary.get("distracted_minutes", 0.0)
    away = summary.get("away_minutes", 0.0)
    causes = summary.get("top_distraction_causes", [])

    goal_txt = f"'{goal}' " if goal else ""
    parts = [
        f"Study session {goal_txt}complete! Focus score {score}% raha — "
        f"{focused} minute focused, sabse lamba streak {streak} minute."
    ]
    if dist > 0 or away > 0:
        parts.append(f"Distracted {dist} min, away {away} min.")
    if causes:
        top_str = ", ".join(f"{c['cause']} ({c['minutes']}m)" for c in causes)
        parts.append(f"Top distractions: {top_str}.")
    return " ".join(parts)
