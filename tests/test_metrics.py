"""Phase 0 tests: reason-coded metrics with a rolling window."""

import time

from buggu import metrics
from buggu.drop_reasons import DropReason


def test_cloud_audio_split_by_cause() -> None:
    m = metrics.Metrics()
    m.record_cloud_audio(metrics.UploadCause.WAKE_TRIGGERED, 2.5)
    m.record_cloud_audio(metrics.UploadCause.WAKE_TRIGGERED, 1.5)
    m.record_cloud_audio(metrics.UploadCause.IDLE_VAD, 4.0)

    snap = m.snapshot()
    assert snap["cloud_audio_seconds_1h"]["wake_triggered"] == 4.0
    assert snap["cloud_audio_seconds_1h"]["idle_vad"] == 4.0
    assert snap["cloud_audio_seconds_total"]["wake_triggered"] == 4.0
    assert "followup" not in snap["cloud_audio_seconds_1h"], "zero causes must be omitted"


def test_rolling_window_expires_old_audio() -> None:
    m = metrics.Metrics()
    m.record_cloud_audio(metrics.UploadCause.OTHER, 10.0)
    now = time.monotonic()
    assert m.window_total("cloud_audio_seconds", window=3600.0) == 10.0
    # Force the entry into the past without sleeping: rewrite its timestamp.
    series = m._series_for("cloud_audio_seconds:other")
    series._events.clear()
    series._events.append((now - 7200.0, 10.0))
    assert m.window_total("cloud_audio_seconds", window=3600.0) == 0.0
    assert m.window_total("cloud_audio_seconds", window=3 * 3600.0) == 10.0


def test_reason_code_counts_are_enumerated_not_free_text() -> None:
    m = metrics.Metrics()
    m.record_wake("porcupine")
    m.record_wake("hotkey")
    m.record_wake_rejected(DropReason.SPEAKER_REJECTED)
    m.record_precloud_block(DropReason.IDLE_NO_WAKE, seconds=1.28)
    m.record_stt_drop(DropReason.HALLUCINATION)

    snap = m.snapshot()
    assert snap["wake_events_1h"] == 2
    assert snap["wake_events_by_source_1h"] == {"hotkey": 1.0, "porcupine": 1.0}
    assert snap["wake_rejected_by_1h"] == {"speaker_rejected": 1.0}
    assert snap["precloud_blocked_by_1h"] == {"idle_no_wake": 1.0}
    assert snap["precloud_blocked_seconds_1h"] == {"idle_no_wake": 1.28}
    assert snap["stt_dropped_by_1h"] == {"hallucination": 1.0}


def test_provider_errors_keyed_by_class_and_errno() -> None:
    m = metrics.Metrics()
    m.record_stt_provider_error("deepgram", ConnectionResetError(10053, "aborted"))
    m.record_stt_provider_error("groq-turbo", TimeoutError("read timed out"))

    errors = m.snapshot()["stt_provider_errors_1h"]
    assert errors.get("deepgram:ConnectionResetError:10053") == 1.0
    assert errors.get("groq-turbo:TimeoutError:-") == 1.0


def test_snapshot_file_round_trip(tmp_path) -> None:
    m = metrics.Metrics()
    m.record_cloud_audio(metrics.UploadCause.IDLE_VAD, 3.25)
    target = tmp_path / "metrics_latest.json"

    assert m.write_snapshot(target) is True
    data = metrics.read_last_snapshot(target)
    assert data is not None
    assert data["cloud_audio_seconds_1h"]["idle_vad"] == 3.25
    assert "snapshot_age_sec" in data
    assert "cloud_audio_seconds" in metrics.format_snapshot_file(data)


def test_format_table_lists_every_cause() -> None:
    table = metrics.Metrics().format_table()
    for cause in metrics.UploadCause:
        assert cause.value in table


def test_global_instance_is_used_by_module_helpers() -> None:
    metrics.METRICS.reset()
    metrics.record_cloud_audio(metrics.UploadCause.FOLLOWUP, 1.0)
    metrics.record_tool_miss()
    snap = metrics.METRICS.snapshot()
    assert snap["cloud_audio_seconds_1h"] == {"followup": 1.0}
    assert snap["tool_miss_1h"] == 1.0
    metrics.METRICS.reset()
