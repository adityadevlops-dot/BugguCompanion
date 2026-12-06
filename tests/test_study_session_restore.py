"""Regression tests for Study Mode session restore.

Bug found on this machine: a 5-hour session started 36 hours earlier was still
FOCUS in SQLite, and ``restore_active_session`` restored it.  Because ``tick()``
counts monotonic time (which resets on reboot), the stale session never expired,
and every "start study mode" was refused with "pehle se chal raha hai".  The UI
also showed the orb as study-active while the camera stayed off.

These tests pin the fix: stale sessions are closed and not restored, recent ones
are still restored, and a manager with no session reports a usable state instead
of None.
"""

from __future__ import annotations

import json
import os

import pytest

from buggu.study.engine import (
    RESTORE_MAX_AGE_FACTOR,
    RESTORE_MAX_AGE_HOURS,
    StudyManager,
    StudyState,
)
from buggu.study.store import StudyStore


@pytest.fixture()
def db_path(tmp_path) -> str:
    return str(tmp_path / "study_restore.db")


def _insert_session(
    store: StudyStore,
    session_id: str,
    *,
    started_ago_s: float,
    planned_min: int,
    elapsed_s: float,
    state: str = "FOCUS",
    goal: str = "test session",
) -> None:
    """Insert a session row directly, faking how long ago it started."""
    import time

    now = time.time()
    checkpoint = {
        "total_elapsed_s": elapsed_s,
        "block_elapsed_s": elapsed_s,
        "saved_wall": now - 60.0,
        "cycle_count": 0,
    }
    with store._conn() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO study_sessions
            (id, goal, state, planned_min, started, ended, strictness, paper_study,
             checkpoint_json, score_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session_id,
                goal,
                state,
                planned_min,
                now - started_ago_s,
                0.0,
                "normal",
                0,
                json.dumps(checkpoint),
                "{}",
            ),
        )


def test_stale_session_is_closed_not_restored(db_path: str) -> None:
    """A session older than its plan (by wall clock) must be closed on startup."""
    store = StudyStore(db_path=db_path)
    _insert_session(store, "study_stale", started_ago_s=36 * 3600, planned_min=300, elapsed_s=7999.0)

    manager = StudyManager(store=store, auto_restore=True)

    assert manager.session_id is None
    assert manager.is_active is False

    row = store.get_session("study_stale")
    assert row is not None
    assert row["state"] == StudyState.COMPLETED.value
    assert float(row["ended"]) > 0.0

    events = [e.get("type") for e in store.get_events("study_stale")]
    assert "session_auto_closed" in events


def test_stale_session_does_not_block_a_new_session(db_path: str) -> None:
    """The user-visible symptom: starting study mode was refused."""
    store = StudyStore(db_path=db_path)
    _insert_session(store, "study_stale", started_ago_s=36 * 3600, planned_min=300, elapsed_s=7999.0)

    manager = StudyManager(store=store, auto_restore=True)
    reply = manager.start_session(goal="fresh revision", minutes=25, interactive_checkin=False)

    assert manager.is_active is True
    assert manager.cfg.goal == "fresh revision"
    assert manager.state == StudyState.FOCUS
    assert "pehle se chal raha" not in reply


def test_recent_session_is_still_restored(db_path: str) -> None:
    """The fix must not throw away a session the user really is in the middle of."""
    store = StudyStore(db_path=db_path)
    _insert_session(store, "study_live", started_ago_s=600, planned_min=300, elapsed_s=600.0)

    manager = StudyManager(store=store, auto_restore=True)

    assert manager.session_id == "study_live"
    assert manager.is_active is True
    assert manager.state == StudyState.FOCUS


def test_open_ended_session_is_restored_below_the_hard_cap(db_path: str) -> None:
    """planned_min=0 means open-ended, so only the hard hour cap may close it."""
    store = StudyStore(db_path=db_path)
    _insert_session(store, "study_open", started_ago_s=3600, planned_min=0, elapsed_s=3600.0)

    manager = StudyManager(store=store, auto_restore=True)
    assert manager.session_id == "study_open"


def test_open_ended_session_above_the_hard_cap_is_closed(db_path: str) -> None:
    store = StudyStore(db_path=db_path)
    hours = RESTORE_MAX_AGE_HOURS + 1.0
    _insert_session(store, "study_ancient", started_ago_s=hours * 3600, planned_min=0, elapsed_s=0.0)

    manager = StudyManager(store=store, auto_restore=True)
    assert manager.session_id is None
    assert store.get_session("study_ancient")["state"] == StudyState.COMPLETED.value


def test_session_just_over_plan_within_grace_is_restored(db_path: str) -> None:
    """Pauses and breaks make a session outlive its planned duration; allow slack."""
    store = StudyStore(db_path=db_path)
    planned_s = 60 * 60
    grace_s = planned_s * (RESTORE_MAX_AGE_FACTOR - 1.0) / 2
    _insert_session(
        store,
        "study_grace",
        started_ago_s=planned_s + grace_s,
        planned_min=60,
        elapsed_s=planned_s * 0.5,
    )

    manager = StudyManager(store=store, auto_restore=True)
    assert manager.session_id == "study_grace"


def test_session_well_over_grace_is_closed(db_path: str) -> None:
    store = StudyStore(db_path=db_path)
    planned_s = 60 * 60
    _insert_session(
        store,
        "study_over",
        started_ago_s=planned_s * (RESTORE_MAX_AGE_FACTOR + 0.5),
        planned_min=60,
        elapsed_s=planned_s * 0.5,
    )

    manager = StudyManager(store=store, auto_restore=True)
    assert manager.session_id is None


def test_manager_with_no_session_reports_usable_state(db_path: str) -> None:
    """`state` used to be None, so `study.state.value` raised on a fresh manager."""
    manager = StudyManager(store=StudyStore(db_path=db_path), auto_restore=False)

    assert manager.is_active is False
    assert manager.state is StudyState.SETUP
    assert manager.state.value == "SETUP"


def test_stale_close_preserves_tracked_time(db_path: str) -> None:
    """Auto-closing must keep the study history, not silently delete the session."""
    store = StudyStore(db_path=db_path)
    _insert_session(store, "study_keep", started_ago_s=40 * 3600, planned_min=300, elapsed_s=4200.0)

    StudyManager(store=store, auto_restore=True)

    row = store.get_session("study_keep")
    score = json.loads(row.get("score_json") or "{}")
    assert score.get("auto_closed") == "stale_restore"
    assert score.get("goal") == "test session"
    assert score.get("state") == StudyState.COMPLETED.value
