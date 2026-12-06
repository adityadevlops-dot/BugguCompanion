r"""Interactive desktop live test for Spotify PWA identity, reuse, SMTC mapping, and playback.

Run on your interactive Windows desktop:
    .\venv\Scripts\python.exe tools\spotify_live_test.py
"""

from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from buggu import pwa_identity, smtc, spotify_api


def main() -> None:
    pwa_identity.enable_per_monitor_dpi()
    sp_info = pwa_identity.discover_pwas(force=True).get("spotify")
    print("Spotify PWA:", sp_info)
    if not sp_info:
        raise SystemExit("Spotify PWA not discovered in Taskbar / Brave Apps .lnk files.")

    sp_aumid = sp_info["aumid"]
    before = pwa_identity.list_windows("spotify")
    print("Spotify windows BEFORE .lnk launch:", [(w["hwnd"], w["title"]) for w in before])

    # Verify whether launching the .lnk reuses/focuses existing Spotify PWA or spawns a new one
    subprocess.Popen(sp_info["launch_cmd"])
    time.sleep(1.5)
    after = pwa_identity.list_windows("spotify")
    print("Spotify windows AFTER .lnk launch:", [(w["hwnd"], w["title"]) for w in after])
    print("Reused existing count?:", len(before), "->", len(after))

    print("\n--- SMTC sessions before play ---")
    for s in pwa_identity.map_smtc_sessions():
        print(" ", s)

    print("\n--- Query 1: 'Arijit Singh ka koi gaana' ---")
    print("Result 1:", spotify_api.play_spotify("Arijit Singh ka koi gaana"))
    print("Exact AUMID SMTC:", smtc.get_aumid_session_state(sp_aumid))

    print("\n--- Query 2: 'Kesariya' ---")
    print("Result 2:", spotify_api.play_spotify("Kesariya"))
    print("Exact AUMID SMTC:", smtc.get_aumid_session_state(sp_aumid))

    print("\n--- Query 3: 'pause' ---")
    print("Result 3:", spotify_api.control_spotify("pause"))
    print("Exact AUMID SMTC after pause:", smtc.get_aumid_session_state(sp_aumid))

    print("\n--- SMTC sessions after test ---")
    for s in pwa_identity.map_smtc_sessions():
        print(" ", s)


if __name__ == "__main__":
    main()
