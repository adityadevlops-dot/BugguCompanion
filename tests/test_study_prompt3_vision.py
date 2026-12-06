"""Unit tests for Study Mode Prompt 3 vision cascade, drowsiness compensation, and paper-study 20m."""

import os
import tempfile

import pytest

from buggu.study.engine import FakeClock, StudyManager
from buggu.study.store import StudyStore
from buggu.study.vision_cascade import Detection, LookDownEpisodeCascade
from buggu.vision_worker import DrowsinessAnalyzer


def run_all() -> None:
    # 1. Drowsiness pitch/gaze compensation: looking down with high raw blink should NOT trigger DROWSY_ALERT
    da = DrowsinessAnalyzer()
    t = 0.0
    for _ in range(85):
        da.update(t, True, blink_score=0.10, jaw_open=0.05, pitch_deg=0.0, eye_look_down=0.0, mean_luma=120.0)
        t += 0.14
    assert da.calib_done

    # Look down (+22 deg, eyeLookDown=0.65, raw blink=0.52) -> compensated blink stays low -> NO drowsy alert
    for _ in range(20):
        evs = da.update(t, True, blink_score=0.52, jaw_open=0.05, pitch_deg=22.0, eye_look_down=0.65, mean_luma=120.0)
        assert not any(e.get("event") == "DROWSY_ALERT" for e in evs), f"False drowsy while looking down: {evs}"
        t += 0.14
    print("1. Drowsiness pitch/gaze compensation (no false drowsy on look-down): PASS")

    # 2. Lighting shift recalibration
    for _ in range(16):
        da.update(t, True, blink_score=0.10, pitch_deg=0.0, mean_luma=200.0)
        t += 0.14
    assert not da.calib_done, "Expected lighting shift to reset calibration"
    print("2. Lighting shift triggers recalibration: PASS")

    # 3. LookDownEpisodeCascade: pitch-only NEVER emits PHONE_ALERT
    cascade = LookDownEpisodeCascade()
    t = 100.0
    for _ in range(40):
        sample, evs = cascade.update_pitch(t, pitch_down=True, is_typing=False, paper_study=False, idle_s=10.0)
        assert not any(e.get("event") == "PHONE_ALERT" for e in evs)
        t += 0.14
    print("3. Pitch-only never emits PHONE_ALERT: PASS")

    # 4. Typing gate suppresses look-down episode
    _, evs_typing = cascade.update_pitch(t, pitch_down=True, is_typing=True)
    assert not cascade.episode_active and evs_typing == []
    print("4. Typing gate suppresses pitch signals: PASS")

    # 5. Positive phone detection with temporal voting (k of n) emits PHONE_ALERT
    t = 200.0
    for _ in range(20):
        cascade.update_pitch(t, pitch_down=True, is_typing=False, paper_study=True)
        t += 0.15
    all_phone_evs = []
    for _ in range(3):
        all_phone_evs.extend(
            cascade.feed_detections(t, [Detection("cell phone", 0.72)], hand_in_lower=True, hand_x=0.5)
        )
        t += 0.25
    assert any(e.get("event") == "PHONE_ALERT" for e in all_phone_evs), "Expected PHONE_ALERT on positive votes"
    print("5. Temporal phone voting + paper_study allows PHONE_ALERT: PASS")

    # 6. 3-min look-down with no book/writing/input emits SOFT_CHECK, and "book padh raha hoon" sets 20-min paper_study
    c2 = LookDownEpisodeCascade(soft_check_s=180.0)
    c2.update_pitch(0.0, pitch_down=True, idle_s=0.0)
    _, evs_3m = c2.update_pitch(181.0, pitch_down=True, idle_s=181.0)
    assert any(e.get("event") == "SOFT_CHECK" for e in evs_3m)

    fd, tmp_db = tempfile.mkstemp(prefix="buggu_p3_", suffix=".db")
    os.close(fd)
    try:
        clock = FakeClock()
        mgr = StudyManager(store=StudyStore(db_path=tmp_db), clock=clock, auto_restore=False)
        mgr.start_session(utterance="study mode 1 ghante DSA")
        reply = mgr.handle_utterance("book padh raha hoon")
        assert mgr.cfg.paper_study is True
        assert "20 minute" in (reply or "")
        clock.advance(21 * 60)
        mgr.tick()
        assert mgr.cfg.paper_study is False
        print("6. 3-min SOFT_CHECK & 'book padh raha hoon' 20-min paper_study: PASS")
    finally:
        try:
            os.remove(tmp_db)
        except OSError:
            pass

    print("PROMPT3_VISION_ALL_OK")


def test_study_prompt3_vision() -> None:
    """Hermetic: drowsiness analyser + cascade + temp StudyStore, no camera."""
    run_all()


if __name__ == "__main__":
    run_all()
