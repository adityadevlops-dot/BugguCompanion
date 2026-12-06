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

    if not config.PICOVOICE_ACCESS_KEY or not config.PORCUPINE_PPN_PATH.exists():
        LOG.warning(
            "STARTUP NOTICE: PICOVOICE_ACCESS_KEY or hey_buggu_windows.ppn not found; "
            "wake word offline, using the hotkey fallback (cloud wake is never used)."
        )

    app = QApplication(sys.argv)
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    app.setQuitOnLastWindowClosed(True)
    win = BugguWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
