"""Entry point for Buggu AI Desktop Companion (supports --selftest and single-instance lock)."""

import os
import signal
import sys
import win32api
import win32event
import winerror
from PySide6.QtWidgets import QApplication

from buggu import config
from buggu.events import LOG
from buggu.pwa_identity import enable_per_monitor_dpi
from buggu.ui import BugguWindow


def main() -> None:
    enable_per_monitor_dpi()
    if "--selftest-pwa" in sys.argv:
        from buggu.pwa_identity import print_selftest_pwa
        print_selftest_pwa()
        sys.exit(0)
    if "--selftest" in sys.argv:
        from buggu.selftest import run_selftest
        sys.exit(run_selftest())
    if "--metrics" in sys.argv:
        from buggu.metrics import METRICS, format_snapshot_file, read_last_snapshot
        snap = read_last_snapshot()
        if snap is not None:
            print(format_snapshot_file(snap))
        else:
            print("No persisted snapshot yet; showing in-process counters.")
        print("\n--- current process ---")
        print(METRICS.format_table())
        sys.exit(0)
    if "--simulate-study" in sys.argv:
        from buggu.study.simulator import run_simulation
        sys.exit(run_simulation())
    if "--housekeep" in sys.argv:
        from buggu import housekeeping

        days = housekeeping.retention_days()
        dry = "--apply" not in sys.argv
        deleted, failed = housekeeping.prune_logs(config.DATA_DIR, days=days, dry_run=dry)
        print(housekeeping.format_report(deleted, failed, dry))
        if dry:
            print("\nRun with --housekeep --apply to delete these files.")
        sys.exit(1 if failed else 0)
    if "--scrub-logs" in sys.argv:
        from buggu import log_hygiene

        secrets = log_hygiene.load_known_secrets()
        reports = log_hygiene.scan_paths(log_hygiene.log_files(config.LOGS_DIR), secrets)
        dirty = [r for r in reports if r.has_sensitive]
        print(f"scanned {len(reports)} log file(s); {len(dirty)} contain secrets or phones")
        for r in dirty:
            print(f"  {r.path}")
        sys.exit(1 if dirty else 0)
    if "--wake-status" in sys.argv:
        # Print the startup notice without opening a window.  The same code path
        # main() uses, so this cannot drift from what a real launch shows.
        from buggu import dsp, startup
        from buggu.wake.whisper_gate import WhisperWakeGate

        gate = None
        if config.ENABLE_WAKE_GATE:
            gate = dsp._build_wake_gate()
        # A DSPWorker without an audio stream: enough to build the same status.
        worker = type("W", (), {})()
        worker.wake_engine = getattr(gate, "engine_name", "none") if gate else "none"
        worker.porcupine_active = bool(gate is not None and gate.available)
        worker.degraded_reason = getattr(gate, "error", "") if gate else "wake_gate_disabled"
        worker._wake_gate = gate
        status = startup.status_from_worker(worker, None)
        level, message = startup.describe(status)
        print(f"[{level.upper()}] {message}")
        print(f"  engine={status.engine} available={status.available} model={status.model or '-'}")
        print(f"  model_path={status.model_path or '-'}")
        if gate is not None:
            gate.close()
        sys.exit(0 if level == "ok" else 0)

    # Single-instance guard so two Buggu processes never fight over the mic.
    # BUGGU_INSTANCE_NAME lets a test harness run a second, isolated instance.
    mutex_name = "BugguAIDesktopCompanionMutex"
    override = os.getenv("BUGGU_INSTANCE_NAME", "").strip()
    if override:
        mutex_name = f"BugguAIDesktopCompanionMutex_{override}"
    _mutex = win32event.CreateMutex(None, False, mutex_name)
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        LOG.warning("Another Buggu instance is already running. Exiting duplicate.")
        sys.exit(0)

    if not config.GROQ_API_KEY:
        LOG.critical("STARTUP FAILED: GROQ_API_KEY is missing in .env")
        print("FATAL: GROQ_API_KEY is missing in .env", file=sys.stderr)
        sys.exit(1)

    app = QApplication(sys.argv)
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    app.setQuitOnLastWindowClosed(True)
    win = BugguWindow()

    # Startup notice: name the engine the pipeline actually built.
    #
    # This used to be a hardcoded check on PICOVOICE_ACCESS_KEY, so it printed
    # "wake word offline, using the hotkey fallback" even when offline Whisper
    # was live and hearing the wake word.  Read the real DSPWorker instead.
    from buggu import startup

    status = startup.status_from_worker(
        win.orchestrator.dsp, getattr(win.orchestrator, "_hotkey", None)
    )
    level, message = startup.describe(status)
    if level == "ok":
        LOG.info(message)
        print(message)
    elif level == "warn":
        LOG.warning(message)
        print(f"WARNING: {message}", file=sys.stderr)
    else:
        LOG.critical(message)
        print("", file=sys.stderr)
        print("=" * 78, file=sys.stderr)
        print(message, file=sys.stderr)
        print("=" * 78, file=sys.stderr)
        print("", file=sys.stderr)

    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
