"""Interactive live test for Buggu Study Mode detectors (WinEventHook, SMTC, Extension Bridge, Idle/D3D).

Run this yourself in an interactive Windows PowerShell session:
    .\\venv\\Scripts\\python.exe tools\\study_events_live_test.py
"""

from __future__ import annotations

import time

from buggu import ext_bridge
from buggu.study.smtc_events import SMTCEventMonitor
from buggu.study.win_events import (
    WinEventMonitor,
    get_input_idle_seconds,
    is_fullscreen_d3d,
)


def main() -> None:
    print("=== Buggu Study Mode Live Detectors Test ===")
    print("Switch windows, open YouTube/Shorts in Brave, play/pause media, or go fullscreen.")
    print("Press Ctrl+C to stop.\n")

    def on_fg(info: dict) -> None:
        print(
            f"[WIN] process={info.get('process')} aumid={info.get('aumid')!r} "
            f"d3d_fs={info.get('fullscreen_d3d')} idle={info.get('idle_s', 0):.1f}s"
        )

    def on_media(m: dict) -> None:
        print(f"[SMTC] app={m.get('app')!r} playing={m.get('is_playing')} title={m.get('title')!r}")

    def on_tab(ev: dict) -> None:
        print(
            f"[EXT] domain={ev.get('domain')} category={ev.get('category')} "
            f"videoId={ev.get('videoId')!r} isShorts={ev.get('isShorts')} audible={ev.get('audible')}"
        )

    ext_bridge.start_bridge()
    ext_bridge.set_study_active(True)
    ext_bridge.register_event_handler(on_tab)

    win_mon = WinEventMonitor(on_foreground=on_fg)
    smtc_mon = SMTCEventMonitor(on_media_changed=on_media)
    win_mon.start()
    smtc_mon.start()

    try:
        while True:
            time.sleep(5)
            print(
                f"[HEARTBEAT] idle={get_input_idle_seconds():.1f}s | "
                f"d3d_fs={is_fullscreen_d3d()} | ext_connected={ext_bridge.is_connected()}"
            )
    except KeyboardInterrupt:
        print("\nStopping live test...")
    finally:
        ext_bridge.set_study_active(False)
        win_mon.stop()
        smtc_mon.stop()
        ext_bridge.stop_bridge()


if __name__ == "__main__":
    main()
