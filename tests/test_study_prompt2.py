"""Scripted event timeline tests (FakeClock) for Study Mode Prompt 2."""

import os
import tempfile

import pytest

from buggu.study.checkin import StudyConfig
from buggu.study.classify import LABEL_DISTRACTION, LABEL_NEUTRAL, LABEL_PENDING, LABEL_STUDY
from buggu.study.engine import FakeClock, StudyManager
from buggu.study.events import ForegroundChanged, InputIdle, MediaChanged, TabChanged
from buggu.study.policy import NudgePolicy
from buggu.study.store import StudyStore
from buggu.study.youtube_meta import clear_metadata_cache, put_cached_metadata


def _make_mgr(tmp_db: str, clock: FakeClock, strict_enforce: bool = False):
    store = StudyStore(db_path=tmp_db)
    nudges: list[str] = []
    enforced: list[dict] = []
    mgr = StudyManager(
        store=store,
        clock=clock,
        policy=NudgePolicy(cooldown_s=45.0, strict_enforce_enabled=strict_enforce),
        on_announce=lambda msg, alert: nudges.append(msg) if alert else None,
        on_enforce_action=lambda ctx: enforced.append(ctx),
        auto_restore=False,
        online_yt_lookup=False,
    )
    return store, mgr, nudges, enforced


def run_all() -> None:
    clear_metadata_cache()
    fd, tmp_db = tempfile.mkstemp(prefix="buggu_p2_", suffix=".db")
    os.close(fd)
    try:
        clock = FakeClock()
        store, mgr, nudges, enforced = _make_mgr(tmp_db, clock, strict_enforce=True)

        # Start 120-min DSA session in strict mode (dwell = 5s) with music_allowed=True
        mgr.start_session(utterance="study mode 2 ghante DSA strict music haan")
        assert mgr.cfg.strictness == "strict"
        assert mgr.cfg.music_allowed is True
        # Advance past 2-minute calibration grace period
        clock.advance(125)
        mgr.tick()

        # 1. DSA lecture on YouTube -> STUDY (no nudge)
        put_cached_metadata("dsa_vid_1", {
            "video_id": "dsa_vid_1",
            "title": "Dynamic Programming Full Course - DSA Lecture",
            "channel": "Striver",
            "duration": 3600,
            "categories": ["Education"],
        })
        mgr.bus.publish(ForegroundChanged(process="brave.exe", hwnd=101))
        mgr.bus.publish(TabChanged(domain="youtube.com", video_id="dsa_vid_1"))
        assert mgr._last_classification.label == LABEL_STUDY
        clock.advance(20)
        mgr.tick()
        assert len(nudges) == 0
        print("1. DSA lecture YouTube -> STUDY (0 nudges): PASS")

        # 2. Shorts feed -> DISTRACTION (nudge after 5s dwell)
        mgr.bus.publish(TabChanged(domain="youtube.com", video_id="short_99", is_shorts=True))
        assert mgr._last_classification.label == LABEL_DISTRACTION
        clock.advance(3)
        mgr.tick()
        assert len(nudges) == 0, "Should not nudge before 5s strict dwell"
        clock.advance(3)
        mgr.tick()
        assert len(nudges) == 1
        assert len(enforced) == 1
        print("2. Shorts feed -> DISTRACTION (nudged + strict enforced after 6s): PASS")

        # Reset back to VS Code & advance past exponential backoff cooldown (90s)
        mgr.bus.publish(ForegroundChanged(process="code.exe", hwnd=102))
        assert mgr._last_classification.label == LABEL_STUDY
        clock.advance(95)
        mgr.tick()

        # 3. Movie trailer -> DISTRACTION -> nudge -> "ye study ke liye hai" learns allow rule
        put_cached_metadata("trailer_1", {
            "video_id": "trailer_1",
            "title": "Pushpa 2 Official Trailer",
            "channel": "Mythri Movie Makers",
            "duration": 180,
            "categories": ["Entertainment"],
        })
        mgr.bus.publish(ForegroundChanged(process="brave.exe", hwnd=101))
        mgr.bus.publish(TabChanged(domain="youtube.com", video_id="trailer_1"))
        assert mgr._last_classification.label == LABEL_DISTRACTION
        clock.advance(6)
        mgr.tick()
        assert len(nudges) == 2
        reply = mgr.handle_utterance("ye study ke liye hai")
        assert "allowlist" in (reply or "")
        rules = store.list_rules(mgr.session_id)
        assert any(r["source"] == "learned" and r["kind"] == "channel" and "mythri" in r["value"] for r in rules)
        # Re-emitting same channel no longer triggers distraction
        mgr.bus.publish(TabChanged(domain="youtube.com", video_id="trailer_1", channel="Mythri Movie Makers"))
        assert mgr._last_classification.label == LABEL_STUDY
        print("3. Movie trailer -> DISTRACTION -> learned allow rule stops alerts: PASS")

        # 4. Game going fullscreen D3D -> DISTRACTION
        clock.advance(185)
        mgr.tick()
        mgr.bus.publish(ForegroundChanged(process="game_unknown.exe", hwnd=202, fullscreen_d3d=True))
        assert mgr._last_classification.label == LABEL_DISTRACTION
        clock.advance(6)
        mgr.tick()
        assert len(nudges) == 3
        print("4. Game going fullscreen D3D -> DISTRACTION (nudged): PASS")

        # 5. Quick 3s alt-tab to Instagram -> NO nudge because of dwell (5s in strict, 15s in normal)
        mgr.bus.publish(ForegroundChanged(process="code.exe", hwnd=102, fullscreen_d3d=False))
        clock.advance(50)
        mgr.tick()
        mgr.bus.publish(ForegroundChanged(process="brave.exe", hwnd=101, fullscreen_d3d=False))
        mgr.bus.publish(TabChanged(domain="instagram.com"))
        assert mgr._last_classification.label == LABEL_DISTRACTION
        clock.advance(3)
        mgr.tick()
        # Switch back to VS Code before 5s dwell expires
        mgr.bus.publish(ForegroundChanged(process="code.exe", hwnd=102))
        clock.advance(10)
        mgr.tick()
        assert len(nudges) == 3, f"Expected no new nudge on 3s alt-tab, got {len(nudges)}"
        print("5. Quick 3s alt-tab -> NO nudge (dwell respected): PASS")

        # 6. Typing in VS Code while music video plays in background -> NO nudge
        mgr.bus.publish(InputIdle(idle_s=0.2, is_typing=True))
        mgr.bus.publish(MediaChanged(app="brave.exe", is_playing=True, title="Lofi Hip Hop Radio - Song"))
        mgr.bus.publish(ForegroundChanged(process="code.exe", hwnd=102))
        assert mgr._last_classification.label in (LABEL_STUDY, LABEL_NEUTRAL)
        clock.advance(30)
        mgr.tick()
        assert len(nudges) == 3
        print("6. Typing in VS Code + background music -> NO nudge: PASS")

        # 7. Uncached YouTube video -> PENDING (never alerts)
        mgr.bus.publish(ForegroundChanged(process="brave.exe", hwnd=101))
        mgr.bus.publish(TabChanged(domain="youtube.com", video_id="unknown_vid_999"))
        assert mgr._last_classification.label == LABEL_PENDING
        clock.advance(30)
        mgr.tick()
        assert len(nudges) == 3
        print("7. Uncached YouTube video -> PENDING (never alerts): PASS")

        print("PROMPT2_TIMELINES_ALL_OK")
    finally:
        try:
            os.remove(tmp_db)
        except OSError:
            pass


def test_study_prompt2_timelines() -> None:
    """Hermetic: scripted FakeClock timeline, temp SQLite, no hardware or network."""
    run_all()


if __name__ == "__main__":
    run_all()
