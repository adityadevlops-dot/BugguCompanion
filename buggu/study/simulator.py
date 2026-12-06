"""Deterministic simulation harness for `python main.py --simulate-study`."""

from __future__ import annotations

import os
import tempfile

from .engine import FakeClock, StudyManager, StudyState
from .events import ForegroundChanged, InputIdle, TabChanged, VisionSignal
from .store import StudyStore


def run_simulation() -> int:
    """Run a scripted end-to-end Study Mode timeline using FakeClock (no camera, no UI)."""
    fd, tmp_db = tempfile.mkstemp(prefix="buggu_sim_", suffix=".db")
    os.close(fd)
    try:
        clock = FakeClock()
        store = StudyStore(db_path=tmp_db)
        spoken: list[str] = []
        mgr = StudyManager(
            store=store,
            clock=clock,
            on_announce=lambda msg, alert: spoken.append(f"[{'ALERT' if alert else 'SPEAK'}] {msg}"),
            auto_restore=False,
        )

        print("=== 1. SETUP Check-in Dialog (Roman + Devanagari + Urdu) ===")
        print("Start:", mgr.start_session(interactive_checkin=True))
        for ans in (
            "DSA graphs aur DP",
            "2 घंटे",
            "50/10",
            "strict",
            "نہیں",
            "हाँ kitaab bhi hai",
            "Colab, Notion, youtube.com",
            "haan door hai",
        ):
            reply = mgr.handle_utterance(ans)
            print(f"  User: {ans!r} -> Buggu: {reply} | state={mgr.state.value}")
        assert mgr.state == StudyState.FOCUS

        print("\n=== 2. FOCUS + Away + Distracted Intervals ===")
        mgr.bus.publish(ForegroundChanged(process="code.exe"))
        clock.advance(600)  # 10 min focus
        mgr.tick()

        mgr.record_focus_interval("away", {"reason": "no_face"})
        mgr.bus.publish(VisionSignal(kind="away"))
        clock.advance(120)  # 2 min away
        mgr.tick()
        mgr.record_focus_interval("focus", {"reason": "returned"})

        mgr.record_focus_interval("distracted", {"domain": "instagram.com", "process": "brave.exe", "label": "DISTRACTION"})
        mgr.bus.publish(TabChanged(domain="instagram.com"))
        clock.advance(180)  # 3 min distracted
        mgr.tick()

        print("  Voice 'ye galat tha':", mgr.handle_utterance("ye galat tha"))
        print("  Voice 'ye study ke liye hai':", mgr.handle_utterance("ye study ke liye hai"))
        assert mgr.focus_interval_kind == "focus"

        print("\n=== 3. PAUSED (Bathroom) + Persistence & Restore ===")
        print("  Voice 'bathroom jaa raha hoon 5 minute':", mgr.handle_utterance("bathroom jaa raha hoon 5 minute"))
        assert mgr.state == StudyState.PAUSED
        clock.advance(300)  # 5 min paused
        mgr.tick()

        # Simulate Buggu restart and restore from SQLite
        mgr_restored = StudyManager(store=store, clock=clock, auto_restore=True)
        print(
            f"  Restored session_id={mgr_restored.session_id} state={mgr_restored.state.value} "
            f"goal={mgr_restored.cfg.goal!r} planned_min={mgr_restored.cfg.duration_min}"
        )
        assert mgr_restored.session_id == mgr.session_id
        assert mgr_restored.state == StudyState.PAUSED
        print("  Voice 'resume':", mgr_restored.handle_utterance("resume"))
        assert mgr_restored.state == StudyState.FOCUS

        print("\n=== 4. Extend + Short Break + Skip Break + Long Break ===")
        print("  Voice 'extend by 120 minutes':", mgr_restored.handle_utterance("extend by 120 minutes"))
        print("  Voice 'break chahiye':", mgr_restored.handle_utterance("break chahiye"))
        assert mgr_restored.state == StudyState.SHORT_BREAK
        print("  Voice 'skip break':", mgr_restored.handle_utterance("skip break"))
        assert mgr_restored.state == StudyState.FOCUS

        # Advance through remaining cycles to trigger LONG_BREAK (cycle 4) and COMPLETED
        for i in range(2):
            clock.advance(50 * 60)
            mgr_restored.tick()
            print(f"  After focus block -> state={mgr_restored.state.value} cycle={mgr_restored.cycle_count}")
            clock.advance(10 * 60)
            mgr_restored.tick()
        clock.advance(50 * 60)
        mgr_restored.tick()
        print(f"  Cycle 4 -> state={mgr_restored.state.value} cycle={mgr_restored.cycle_count}")
        assert mgr_restored.state == StudyState.LONG_BREAK

        # Finish long break and complete remaining focus time
        clock.advance(20 * 60)
        mgr_restored.tick()
        assert mgr_restored.state == StudyState.FOCUS
        clock.advance(80 * 60)
        mgr_restored.tick()
        print(f"  After planned duration -> state={mgr_restored.state.value}")
        assert mgr_restored.state == StudyState.COMPLETED
        summary = mgr_restored.last_summary or {}
        print("\n=== 5. Completed Session Summary ===")
        print("  Summary:", summary)

        print("\n=== 6. One-Sentence Start + Aborted Session + Stats ===")
        mgr2 = StudyManager(store=store, clock=clock, auto_restore=False)
        print("  One-sentence:", mgr2.start_session(utterance="study mode 2 ghante DSA"))
        assert mgr2.state == StudyState.FOCUS
        assert mgr2.cfg.duration_min == 120
        clock.advance(300)
        mgr2.tick()
        aborted = mgr2.abort_session()
        print("  Aborted summary:", aborted)
        assert mgr2.state == StudyState.ABORTED

        stats = store.get_study_stats("today", now_wall=clock.wall())
        print("  get_study_stats('today'):", stats)

        print("\n=== 7. Two-Hour Scripted Timeline (Policy, Anti-Annoyance, Learning, Hand-Computed Score) ===")
        clock2 = FakeClock()
        voice_nudges: list[tuple[float, str]] = []
        mgr3 = StudyManager(
            store=store,
            clock=clock2,
            on_announce=lambda msg, alert: voice_nudges.append((clock2.monotonic(), msg)) if alert else None,
            auto_restore=False,
            online_yt_lookup=False,
        )
        mgr3.start_session(utterance="study mode 2 ghante Algorithms normal 50/10")
        assert mgr3.state == StudyState.FOCUS

        # Calibration 120s + 180s focus = 300s focus
        mgr3.bus.publish(ForegroundChanged(process="code.exe", hwnd=10))
        clock2.advance(300)
        mgr3.tick()

        # Typing gate: 60s on instagram while typing (idle_s=0.5) -> 0 nudges, 0 distracted
        nudges_before = len(voice_nudges)
        mgr3.bus.publish(InputIdle(idle_s=0.5, is_typing=True))
        mgr3.bus.publish(ForegroundChanged(process="brave.exe", hwnd=11))
        mgr3.bus.publish(TabChanged(domain="instagram.com"))
        clock2.advance(60)
        mgr3.tick()
        assert len(voice_nudges) == nudges_before, "No nudge allowed while typing!"

        # Stop typing -> distraction for 60s -> triggers nudge -> "ye galat tha" raises threshold
        mgr3.bus.publish(InputIdle(idle_s=10.0, is_typing=False))
        mgr3.bus.publish(ForegroundChanged(process="brave.exe", hwnd=11))
        mgr3.bus.publish(TabChanged(domain="reddit.com"))
        clock2.advance(60)
        mgr3.tick()
        assert len(voice_nudges) == nudges_before + 1
        print("  False alarm feedback:", mgr3.handle_utterance("ye galat tha"))
        print("  Learned thresholds:", mgr3.policy.thresholds)
        assert mgr3.policy.thresholds["DISTRACTION_dwell_bonus_s"] == 10.0

        # Meeting mode: 120s on meet.google.com -> 0 nudges
        nudges_before = len(voice_nudges)
        mgr3.bus.publish(TabChanged(domain="meet.google.com"))
        clock2.advance(120)
        mgr3.tick()
        assert len(voice_nudges) == nudges_before, "No nudge allowed during meeting!"

        # Drowsy events (1st -> water, 2nd -> short break, 3rd -> longer break)
        mgr3.bus.publish(ForegroundChanged(process="code.exe", hwnd=10))
        mgr3.bus.publish(VisionSignal(kind="drowsy"))
        clock2.advance(100)
        mgr3.tick()
        mgr3.bus.publish(VisionSignal(kind="drowsy"))
        clock2.advance(200)
        mgr3.tick()
        mgr3.bus.publish(VisionSignal(kind="drowsy"))

        # Away interval: 20s (<30s ignore), +40s (60s -> silent pulse), +70s (>120s -> PAUSE_TIMER), then return
        mgr3.bus.publish(VisionSignal(kind="away"))
        clock2.advance(20)
        mgr3.tick()
        assert mgr3.state == StudyState.FOCUS
        clock2.advance(40)
        mgr3.tick()
        assert mgr3.silent_pulses_count >= 1
        clock2.advance(70)
        mgr3.tick()
        assert mgr3.state == StudyState.PAUSED
        mgr3.bus.publish(VisionSignal(kind="present"))
        assert mgr3.state == StudyState.FOCUS

        # Doubt & task queue extras
        print("  Doubt:", mgr3.handle_utterance("ye doubt note kar lo Dijkstra negative edges"))
        print("  Task:", mgr3.handle_utterance("agla task"))
        print("  Progress:", mgr3.handle_utterance("ab tak kitna padha"))

        # Complete remaining time of 2-hour session including a Pomodoro break
        while mgr3.is_active:
            if mgr3.state == StudyState.SHORT_BREAK:
                nudges_brk = len(voice_nudges)
                mgr3.bus.publish(TabChanged(domain="instagram.com"))
                clock2.advance(600)
                mgr3.tick()
                assert len(voice_nudges) == nudges_brk, "No distraction nudge allowed during break!"
                mgr3.bus.publish(ForegroundChanged(process="code.exe", hwnd=10))
            else:
                clock2.advance(300)
                mgr3.tick()

        # Verify global cap <= 3 voice nudges in any 10-min (600s) window
        for i, (ts, _) in enumerate(voice_nudges):
            in_win = sum(1 for t2, _ in voice_nudges if ts <= t2 <= ts + 600.0)
            assert in_win <= 3, f"Voice nudge cap exceeded: {in_win} in 10 min"

        # Hand-computed focus score check from components
        sum3 = mgr3.last_summary or {}
        comp = sum3["components"]
        expected_pct = round(
            (comp["focused_s"] / (comp["focused_s"] + comp["distracted_s"] + comp["away_during_focus_s"])) * 100.0,
            1,
        )
        assert sum3["focus_score_pct"] == expected_pct
        print(
            f"  2-Hr Timeline Summary: focus_score={sum3['focus_score_pct']}% (hand-computed={expected_pct}%), "
            f"voice_nudges={len(voice_nudges)}, silent_pulses={mgr3.silent_pulses_count}, "
            f"thresholds={mgr3.policy.thresholds}"
        )
        print("  Key points saved:", mgr3.handle_utterance("1. Dijkstra, 2. Bellman-Ford, 3. DAG shortest path"))
        print("\nSIMULATE_STUDY_ALL_OK")
        return 0
    finally:
        try:
            os.remove(tmp_db)
        except OSError:
            pass
