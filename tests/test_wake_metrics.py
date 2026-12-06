"""Wake-gate telemetry: percentiles, segments/hour, cloud-without-wake.

These are pure in-memory tests: no model, no audio, no network.  They exist
because the numbers in ``--metrics`` decide whether a pre-filter is justified,
and a wrong percentile would justify the wrong change.
"""

from __future__ import annotations

import json
import time

from buggu import metrics


def _fresh() -> metrics.Metrics:
    return metrics.Metrics()


def test_percentiles_are_nearest_rank_and_report_the_sample_count() -> None:
    m = _fresh()
    for value in range(1, 101):  # 1..100 ms
        m.increment("wake_decode_ms", float(value))
    stats = m.percentiles("wake_decode_ms")
    assert stats["count"] == 100
    assert stats["p50"] == 50.0, "p50 of 1..100 must be 50, not 50.5"
    assert stats["p95"] == 95.0
    assert stats["p99"] == 99.0
    assert stats["max"] == 100.0


def test_percentiles_are_empty_without_samples() -> None:
    m = _fresh()
    assert m.percentiles("wake_decode_ms") == {}


def test_percentiles_ignore_samples_outside_the_window() -> None:
    m = _fresh()
    now = time.monotonic()
    # Backdate by registering on the series directly: the public increment() has
    # no clock knob, which is deliberate, so the test reaches for the series.
    m._series_for("wake_decode_ms").add(5000.0, now=now - 7200)
    m.increment("wake_decode_ms", 700.0)
    stats = m.percentiles("wake_decode_ms", window=3600, now=now)
    assert stats["count"] == 1
    assert stats["p50"] == 700.0


def test_wake_decode_and_cpu_are_separate_series() -> None:
    """Latency and cost must not be averaged together: they answer two questions."""
    m = _fresh()
    m.record_wake_decode(decode_ms=800.0, cpu_pct=350.0)
    m.record_wake_decode(decode_ms=900.0, cpu_pct=360.0)
    snap = m.snapshot()
    assert snap["wake_decodes_1h"] == 2
    assert snap["wake_decode_ms_1h"]["p50"] == 800.0
    assert snap["wake_decode_cpu_pct_1h"]["p50"] == 350.0


def test_wake_latency_fired_and_rejected_are_kept_apart() -> None:
    m = _fresh()
    m.record_wake_latency("whisper", 1200.0, fired=True)
    m.record_wake_latency("whisper", 400.0, fired=True)
    m.record_wake_latency("whisper", 900.0, fired=False)
    snap = m.snapshot()
    assert snap["wake_latency_fired_ms_1h"]["count"] == 2
    assert snap["wake_latency_rejected_ms_1h"]["count"] == 1
    assert snap["wake_outcome_1h"] == {"fired": 2.0, "rejected": 1.0}


def test_wake_segments_split_submitted_from_skipped() -> None:
    m = _fresh()
    m.record_wake_segment(1.5, submitted=True)
    m.record_wake_segment(0.9, submitted=True)
    m.record_wake_segment(0.2, submitted=False)
    snap = m.snapshot()
    assert snap["wake_segments_local_1h"] == 3
    assert snap["wake_segments_decoded_1h"] == 2
    assert snap["wake_segments_skipped_1h"] == 1
    assert snap["wake_segment_seconds_1h"] == 2.6


def test_cloud_without_wake_is_counted_per_cause() -> None:
    m = _fresh()
    m.record_cloud_without_wake("idle_vad", 2.5)
    m.record_cloud_without_wake("sleep_vad", 1.0)
    snap = m.snapshot()
    assert snap["cloud_without_wake_1h"] == {"idle_vad": 1.0, "sleep_vad": 1.0}
    assert snap["cloud_without_wake_seconds_1h"]["idle_vad"] == 2.5


def test_table_and_snapshot_share_the_wake_rows() -> None:
    """``main.py --metrics`` reads the JSON file; the table must not drift."""
    m = _fresh()
    m.record_wake_decode(810.0, 340.0)
    m.record_wake_latency("whisper", 1300.0, fired=True)
    m.record_wake_segment(1.2, submitted=True)
    m.record_cloud_without_wake("idle_vad", 1.0)

    table = m.format_table()
    assert "wake_decode(1h)" in table
    assert "wake_decode_cpu(1h)" in table
    assert "wake_latency_fired(1h)" in table
    assert "wake_segments(1h)" in table
    assert "cloud_without_wake(1h)" in table
    assert "idle_vad=1" in table

    written = metrics.format_snapshot_file(json.loads(m.to_json()))
    for row in ("wake_decode(1h)", "wake_latency_fired(1h)", "cloud_without_wake(1h)"):
        assert row in written, row


def test_no_data_is_said_out_loud_not_zero() -> None:
    """A confident "p50=0ms" would hide a broken gate."""
    table = _fresh().format_table()
    assert "wake_decode(1h)          no data" in table
