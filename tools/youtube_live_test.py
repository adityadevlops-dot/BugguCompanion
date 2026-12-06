r"""Interactive desktop live test for play_youtube() via pwa_identity + deeplink_spawn + SMTC.

Run on your interactive Windows desktop:
    .\venv\Scripts\python.exe tools\youtube_live_test.py
"""

from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from buggu import browser_ctrl, pwa_identity, smtc


def main() -> None:
    pwa_identity.enable_per_monitor_dpi()
    yt_info = pwa_identity.discover_pwas(force=True).get("youtube")
    print("YouTube PWA:", yt_info)
    if not yt_info:
        raise SystemExit("YouTube PWA not discovered in Taskbar / Brave Apps .lnk files.")

    print("\n--- Scenario 1: Song ('Kesariya Arijit Singh') ---")
    res1 = browser_ctrl.play_youtube("Kesariya Arijit Singh")
    print("Result 1:", res1)
    print("SMTC 1:", smtc.get_aumid_session_state(yt_info["aumid"]))
    print("Open YouTube PWA windows:", [(w["hwnd"], w["title"]) for w in pwa_identity.list_windows("youtube")])

    time.sleep(2.0)
    print("\n--- Scenario 2: Podcast ('Lex Fridman AI podcast') ---")
    res2 = browser_ctrl.play_youtube("Lex Fridman AI podcast")
    print("Result 2:", res2)
    print("SMTC 2:", smtc.get_aumid_session_state(yt_info["aumid"]))
    print("Open YouTube PWA windows:", [(w["hwnd"], w["title"]) for w in pwa_identity.list_windows("youtube")])

    time.sleep(1.5)
    print("\n--- Scenario 3: Controls (pause -> resume -> next) ---")
    print("Pause:", browser_ctrl.youtube_video_js("pause"))
    time.sleep(1.0)
    print("SMTC after pause:", smtc.get_aumid_session_state(yt_info["aumid"]))
    print("Resume:", browser_ctrl.youtube_video_js("play"))
    time.sleep(1.0)
    print("SMTC after resume:", smtc.get_aumid_session_state(yt_info["aumid"]))
    print("Next:", browser_ctrl.youtube_video_js("next"))
    time.sleep(1.5)
    print("SMTC after next:", smtc.get_aumid_session_state(yt_info["aumid"]))


if __name__ == "__main__":
    main()
