"""SQLite persistence for Study Mode sessions, segments, events, rules, tasks, and stats."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
import json
import sqlite3
from typing import Any, Optional

from .. import memory

# Only these privacy-safe keys are persisted in meta_json / detail_json.
# Full URLs and raw window titles are intentionally stripped.
_ALLOWED_META_KEYS = frozenset({
    "domain",
    "process",
    "video_id",
    "channel",
    "aumid",
    "label",
    "reason",
    "expected_min",
    "cycle",
    "cause",
    "kind",
})


def sanitize_meta(meta: dict[str, Any] | None) -> dict[str, Any]:
    """Keep only privacy-safe metadata (never store full URLs or personal window titles)."""
    if not meta:
        return {}
    clean: dict[str, Any] = {}
    for k, v in meta.items():
        if k in _ALLOWED_META_KEYS and v is not None and v != "":
            clean[k] = v
    return clean


class StudyStore:
    """Thin data-access layer over Buggu's SQLite DB (or an in-memory/custom DB for simulation)."""

    def __init__(self, db_path: Optional[str] = None) -> None:
        self._db_path = db_path
        if db_path is not None:
            self._init_custom_db()
        else:
            memory.init_db()

    def _conn(self) -> sqlite3.Connection:
        if self._db_path is None:
            return memory._get_conn()
        conn = sqlite3.connect(self._db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_custom_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS study_sessions (
                    id TEXT PRIMARY KEY,
                    goal TEXT NOT NULL DEFAULT '',
                    planned_min INTEGER NOT NULL DEFAULT 60,
                    strictness TEXT NOT NULL DEFAULT 'normal',
                    paper_study INTEGER NOT NULL DEFAULT 0,
                    started REAL NOT NULL DEFAULT 0.0,
                    ended REAL NOT NULL DEFAULT 0.0,
                    state TEXT NOT NULL DEFAULT 'SETUP',
                    score_json TEXT NOT NULL DEFAULT '{}',
                    checkpoint_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS study_segments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    start REAL NOT NULL,
                    end REAL NOT NULL DEFAULT 0.0,
                    meta_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS study_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    ts REAL NOT NULL,
                    type TEXT NOT NULL,
                    severity TEXT NOT NULL DEFAULT 'info',
                    detail_json TEXT NOT NULL DEFAULT '{}',
                    user_feedback TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS study_rules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL DEFAULT '',
                    scope TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    value TEXT NOT NULL,
                    action TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'user'
                );
                CREATE TABLE IF NOT EXISTS study_tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    text TEXT NOT NULL,
                    est_min INTEGER NOT NULL DEFAULT 0,
                    done INTEGER NOT NULL DEFAULT 0
                );
                """
            )

    def create_session(
        self,
        session_id: str,
        goal: str,
        planned_min: int,
        strictness: str,
        paper_study: bool,
        started: float,
        state: str,
        checkpoint: dict[str, Any] | None = None,
    ) -> None:
        with memory._LOCK, self._conn() as conn:
            conn.execute(
                """
                INSERT INTO study_sessions (id, goal, planned_min, strictness, paper_study, started, ended, state, score_json, checkpoint_json)
                VALUES (?, ?, ?, ?, ?, ?, 0.0, ?, '{}', ?)
                """,
                (
                    session_id,
                    goal,
                    int(planned_min),
                    strictness,
                    1 if paper_study else 0,
                    float(started),
                    state,
                    json.dumps(checkpoint or {}),
                ),
            )

    def update_session_checkpoint(
        self,
        session_id: str,
        state: str,
        planned_min: int,
        goal: str,
        strictness: str,
        paper_study: bool,
        checkpoint: dict[str, Any],
    ) -> None:
        with memory._LOCK, self._conn() as conn:
            conn.execute(
                """
                UPDATE study_sessions
                SET state = ?, planned_min = ?, goal = ?, strictness = ?, paper_study = ?, checkpoint_json = ?
                WHERE id = ?
                """,
                (
                    state,
                    int(planned_min),
                    goal,
                    strictness,
                    1 if paper_study else 0,
                    json.dumps(checkpoint),
                    session_id,
                ),
            )

    def finish_session(
        self,
        session_id: str,
        state: str,
        ended: float,
        score: dict[str, Any],
    ) -> None:
        with memory._LOCK, self._conn() as conn:
            conn.execute(
                """
                UPDATE study_sessions
                SET state = ?, ended = ?, score_json = ?, checkpoint_json = '{}'
                WHERE id = ?
                """,
                (state, float(ended), json.dumps(score), session_id),
            )

    def get_active_session(self) -> Optional[dict[str, Any]]:
        with memory._LOCK, self._conn() as conn:
            row = conn.execute(
                """
                SELECT * FROM study_sessions
                WHERE state IN ('SETUP', 'FOCUS', 'SHORT_BREAK', 'LONG_BREAK', 'PAUSED')
                ORDER BY started DESC LIMIT 1
                """
            ).fetchone()
            return dict(row) if row else None

    def get_session(self, session_id: str) -> Optional[dict[str, Any]]:
        with memory._LOCK, self._conn() as conn:
            row = conn.execute("SELECT * FROM study_sessions WHERE id = ?", (session_id,)).fetchone()
            return dict(row) if row else None

    def start_segment(
        self,
        session_id: str,
        kind: str,
        start: float,
        meta: dict[str, Any] | None = None,
    ) -> int:
        with memory._LOCK, self._conn() as conn:
            cur = conn.execute(
                "INSERT INTO study_segments (session_id, kind, start, end, meta_json) VALUES (?, ?, ?, 0.0, ?)",
                (session_id, kind, float(start), json.dumps(sanitize_meta(meta))),
            )
            return int(cur.lastrowid)

    def close_segment(self, segment_id: int, end: float) -> None:
        with memory._LOCK, self._conn() as conn:
            conn.execute(
                "UPDATE study_segments SET end = ? WHERE id = ? AND end = 0.0",
                (float(end), int(segment_id)),
            )

    def get_segments(self, session_id: str) -> list[dict[str, Any]]:
        with memory._LOCK, self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM study_segments WHERE session_id = ? ORDER BY start ASC, id ASC",
                (session_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def log_event(
        self,
        session_id: str,
        ts: float,
        event_type: str,
        severity: str = "info",
        detail: dict[str, Any] | None = None,
        user_feedback: str = "",
    ) -> int:
        with memory._LOCK, self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO study_events (session_id, ts, type, severity, detail_json, user_feedback)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (session_id, float(ts), event_type, severity, json.dumps(sanitize_meta(detail)), user_feedback),
            )
            return int(cur.lastrowid)

    def mark_last_alert_false_positive(self, session_id: str) -> bool:
        with memory._LOCK, self._conn() as conn:
            row = conn.execute(
                """
                SELECT id FROM study_events
                WHERE session_id = ? AND severity IN ('nudge', 'alert', 'warn')
                ORDER BY id DESC LIMIT 1
                """,
                (session_id,),
            ).fetchone()
            if not row:
                return False
            conn.execute(
                "UPDATE study_events SET user_feedback = 'false_positive' WHERE id = ?",
                (row["id"],),
            )
            return True

    def get_events(self, session_id: str) -> list[dict[str, Any]]:
        with memory._LOCK, self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM study_events WHERE session_id = ? ORDER BY ts ASC, id ASC",
                (session_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def add_rule(
        self,
        scope: str,
        kind: str,
        value: str,
        action: str,
        source: str = "user",
        session_id: str = "",
    ) -> int:
        val = value.strip().lower()
        with memory._LOCK, self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO study_rules (session_id, scope, kind, value, action, source)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (session_id if scope == "session" else "", scope, kind, val, action, source),
            )
            return int(cur.lastrowid)

    def list_rules(self, session_id: str = "") -> list[dict[str, Any]]:
        with memory._LOCK, self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM study_rules
                WHERE scope = 'global' OR (scope = 'session' AND session_id = ?)
                ORDER BY id ASC
                """,
                (session_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def add_study_task(self, session_id: str, text: str, est_min: int = 0) -> int:
        with memory._LOCK, self._conn() as conn:
            cur = conn.execute(
                "INSERT INTO study_tasks (session_id, text, est_min, done) VALUES (?, ?, ?, 0)",
                (session_id, text.strip(), int(est_min)),
            )
            return int(cur.lastrowid)

    def get_study_stats(self, range_name: str = "today", now_wall: float | None = None) -> dict[str, Any]:
        """Aggregate completed/active study sessions for 'today' or 'week'."""
        now_dt = datetime.fromtimestamp(now_wall) if now_wall is not None else datetime.now()
        if (range_name or "today").strip().lower() in ("week", "weekly", "7d", "7 days"):
            start_dt = (now_dt - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
            label = "week"
        else:
            start_dt = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
            label = "today"
        start_ts = start_dt.timestamp()

        with memory._LOCK, self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM study_sessions WHERE started >= ? ORDER BY started DESC",
                (start_ts,),
            ).fetchall()

        total_focused_s = 0.0
        total_distracted_s = 0.0
        total_away_s = 0.0
        total_nudges = 0
        total_drowsy = 0
        sessions_count = len(rows)
        bucket_focus: Counter[str] = Counter()
        cause_totals: Counter[str] = Counter()

        for r in rows:
            try:
                sc = json.loads(r["score_json"] or "{}")
            except Exception:
                sc = {}
            comp = sc.get("components", {})
            fs = float(comp.get("focused_s", 0.0))
            total_focused_s += fs
            total_distracted_s += float(comp.get("distracted_s", 0.0))
            total_away_s += float(comp.get("away_during_focus_s", 0.0))
            total_nudges += int(sc.get("nudges_count", 0))
            total_drowsy += int(sc.get("drowsy_events", 0))

            started_ts = float(r["started"] or 0.0)
            if started_ts > 0 and fs > 0:
                hr = datetime.fromtimestamp(started_ts).hour
                bucket = (
                    "morning" if 5 <= hr < 12
                    else "afternoon" if 12 <= hr < 17
                    else "evening" if 17 <= hr < 22
                    else "night"
                )
                bucket_focus[bucket] += fs

            for c in sc.get("top_distraction_causes") or []:
                cause_totals[str(c.get("cause", "unknown"))] += float(c.get("minutes", 0.0))

        denom = total_focused_s + total_distracted_s + total_away_s
        focus_pct = round((total_focused_s / denom) * 100.0, 1) if denom > 0 else 0.0
        best_time = bucket_focus.most_common(1)[0][0] if bucket_focus else "n/a"
        top_sources = [
            {"cause": k, "minutes": round(v, 1)}
            for k, v in cause_totals.most_common(3)
        ]
        return {
            "range": label,
            "sessions_count": sessions_count,
            "focused_minutes": round(total_focused_s / 60.0, 1),
            "distracted_minutes": round(total_distracted_s / 60.0, 1),
            "away_minutes": round(total_away_s / 60.0, 1),
            "drowsy_events": total_drowsy,
            "nudges_count": total_nudges,
            "focus_score_pct": focus_pct,
            "best_focus_time_of_day": best_time,
            "top_distraction_sources": top_sources,
        }


def get_study_stats(range_name: str = "today") -> dict[str, Any]:
    return StudyStore().get_study_stats(range_name)
