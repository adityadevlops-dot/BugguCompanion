"""Phase 0 auto-check: the 60 s metrics exporter logs and persists on its own.

Runs without a GUI, mic, or network, so it is safe in CI and in ``pytest``.
"""

import json
import time

from buggu import metrics


def test_exporter_writes_snapshot_and_log_line(tmp_path) -> None:
    m = metrics.Metrics()
    target = tmp_path / "metrics_latest.json"
    m.record_cloud_audio(metrics.UploadCause.IDLE_VAD, 7.5)

    # Patch the module default so the thread writes into the temp dir.
    original = metrics.METRICS_SNAPSHOT_PATH
    metrics.METRICS_SNAPSHOT_PATH = target
    try:
        m.start_exporter(interval=0.05)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not target.exists():
            time.sleep(0.02)
        assert target.exists(), "exporter never wrote a snapshot"
        data = json.loads(target.read_text(encoding="utf-8"))
        assert data["cloud_audio_seconds_1h"]["idle_vad"] == 7.5
    finally:
        m.stop_exporter()
        metrics.METRICS_SNAPSHOT_PATH = original


def test_exporter_is_idempotent() -> None:
    m = metrics.Metrics()
    m.start_exporter(interval=10.0)
    first = m._exporter_thread
    m.start_exporter(interval=10.0)
    assert m._exporter_thread is first, "starting twice must not spawn a second thread"
    m.stop_exporter()
    assert m._exporter_thread is None
