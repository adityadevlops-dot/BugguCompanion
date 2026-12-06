"""Interactive desktop probe for Brave/Spotify/YouTube PWAs (writes docs/PWA_INVESTIGATION_LIVE.md).

Read-only except for the two announced YouTube PWA deep-link launch tests. Sends no keystrokes, closes nothing.
"""

import asyncio
import ctypes
from ctypes import wintypes
from pathlib import Path
import re
import subprocess
import time
from typing import Any

import psutil
from rapidfuzz import fuzz
import win32api
import win32com.client
from win32com.propsys import propsys, pscon
import win32gui
import win32process

BASE_DIR = Path(__file__).resolve().parent.parent
OUT_MD = BASE_DIR / "docs" / "PWA_INVESTIGATION_LIVE.md"


def _enable_per_monitor_dpi() -> str:
    """Set Per-Monitor V2 DPI awareness at process start."""
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ok = ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        if ok:
            return "PER_MONITOR_AWARE_V2 (-4)"
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return "PROCESS_PER_MONITOR_DPI_AWARE (2)"
    except Exception as exc:
        return f"DPI_AWARENESS_FAILED ({exc})"


def _get_monitors_scaling() -> list[dict[str, Any]]:
    monitors: list[dict[str, Any]] = []
    shcore = ctypes.windll.shcore
    for idx, (hmon, _hdc, rect) in enumerate(win32api.EnumDisplayMonitors(), start=1):
        dx = ctypes.c_uint()
        dy = ctypes.c_uint()
        try:
            shcore.GetDpiForMonitor(int(hmon), 0, ctypes.byref(dx), ctypes.byref(dy))
            dpi = int(dx.value)
        except Exception:
            dpi = 96
        scale_pct = round((dpi / 96.0) * 100)
        monitors.append({
            "monitor": idx,
            "rect": rect,
            "dpi": dpi,
            "scale_pct": scale_pct,
        })
    return monitors


def _get_window_aumid(hwnd: int) -> str:
    try:
        ps = propsys.SHGetPropertyStoreForWindow(hwnd, propsys.IID_IPropertyStore)
        val = ps.GetValue(pscon.PKEY_AppUserModel_ID).GetValue()
        return str(val or "").strip()
    except Exception as exc:
        return f"ERR: {exc}"


def _list_brave_windows() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    def _cb(hwnd: int, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            if not title:
                return True
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if not pid:
                return True
            proc = psutil.Process(pid)
            exe_name = (proc.name() or "").lower()
            if exe_name not in ("brave.exe", "chrome_proxy.exe"):
                return True
            try:
                exe_path = proc.exe()
                cmdline = " ".join(proc.cmdline())
            except Exception as exc:
                exe_path = f"ERR: {exc}"
                cmdline = ""
            rows.append({
                "hwnd": hwnd,
                "class": win32gui.GetClassName(hwnd) or "",
                "title": title,
                "pid": pid,
                "exe": exe_path,
                "cmdline": cmdline,
                "aumid": _get_window_aumid(hwnd),
            })
        except Exception:
            pass
        return True

    win32gui.EnumWindows(_cb, None)
    return rows


async def _dump_smtc_sessions() -> list[dict[str, Any]]:
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as SessionManager,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
    )

    status_names = {
        int(PlaybackStatus.CLOSED): "CLOSED",
        int(PlaybackStatus.OPENED): "OPENED",
        int(PlaybackStatus.CHANGING): "CHANGING",
        int(PlaybackStatus.STOPPED): "STOPPED",
        int(PlaybackStatus.PLAYING): "PLAYING",
        int(PlaybackStatus.PAUSED): "PAUSED",
    }
    mgr = await SessionManager.request_async()
    out: list[dict[str, Any]] = []
    for s in mgr.get_sessions():
        info = s.get_playback_info()
        st_int = int(info.playback_status)
        st_name = status_names.get(st_int, f"UNKNOWN_{st_int}")
        props = await s.try_get_media_properties_async()
        out.append({
            "source_aumid": (s.source_app_user_model_id or "").strip(),
            "status": st_name,
            "title": (props.title or "").strip() if props else "",
            "artist": (props.artist or "").strip() if props else "",
        })
    return out


def _read_youtube_lnk() -> tuple[str, str]:
    """Read YouTube PWA chrome_proxy.exe target and --app-id dynamically from .lnk."""
    candidates = [
        Path.home() / "AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Brave Apps/YouTube.lnk",
        Path.home() / "AppData/Roaming/Microsoft/Internet Explorer/Quick Launch/User Pinned/TaskBar/YouTube.lnk",
    ]
    shell = win32com.client.Dispatch("WScript.Shell")
    for lnk in candidates:
        if lnk.exists():
            sc = shell.CreateShortCut(str(lnk))
            target = str(sc.TargetPath or "").strip()
            args = str(sc.Arguments or "")
            m = re.search(r"--app-id=([a-z0-9]+)", args, re.I)
            if target and m:
                return target, m.group(1)
    return "", ""


def _run_launch_test(exe: str, args: list[str], label: str, before_wins: list[dict[str, Any]]) -> dict[str, Any]:
    before_count = len(before_wins)
    before_titles = {w["hwnd"]: w["title"] for w in before_wins}
    subprocess.Popen([exe, *args])

    deadline = time.monotonic() + 6.0
    after_wins = before_wins
    reused_changed: list[tuple[int, str, str]] = []
    new_wins: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        time.sleep(0.4)
        after_wins = _list_brave_windows()
        reused_changed = [
            (w["hwnd"], before_titles[w["hwnd"]], w["title"])
            for w in after_wins
            if w["hwnd"] in before_titles and w["title"] != before_titles[w["hwnd"]]
        ]
        new_wins = [w for w in after_wins if w["hwnd"] not in before_titles]
        if reused_changed or new_wins:
            break

    return {
        "label": label,
        "cmd": " ".join([exe, *args]),
        "count_before": before_count,
        "count_after": len(after_wins),
        "reused_title_changes": reused_changed,
        "new_windows": [(w["hwnd"], w["title"]) for w in new_wins],
    }


def main() -> None:
    dpi_mode = _enable_per_monitor_dpi()
    monitors = _get_monitors_scaling()
    wins = _list_brave_windows()
    smtc_sessions = asyncio.run(_dump_smtc_sessions())

    # Match SMTC sessions to windows by title
    for s in smtc_sessions:
        best_hwnd = None
        best_title = ""
        best_score = 0
        for w in wins:
            if not s["title"]:
                continue
            sc = max(
                fuzz.partial_ratio(s["title"].lower(), w["title"].lower()),
                fuzz.token_set_ratio(s["title"].lower(), w["title"].lower()),
            )
            if sc > best_score:
                best_score = sc
                best_hwnd = w["hwnd"]
                best_title = w["title"]
        s["matched_hwnd"] = best_hwnd if best_score >= 55 else None
        s["matched_window_title"] = best_title if best_score >= 55 else ""
        s["match_score"] = best_score

    # Announce and run deep-link launch test
    print("\n=== ANNOUNCED LAUNCH TEST (YouTube PWA Deep-Link) ===")
    print("This script is read-only except for launching the YouTube PWA twice with your test URL.")
    test_url = input("Enter a YouTube video URL (or press Enter for default https://www.youtube.com/watch?v=dQw4w9WgXcQ): ").strip()
    if not test_url:
        test_url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    yt_exe, yt_app_id = _read_youtube_lnk()
    launch_results: list[dict[str, Any]] = []
    if yt_exe and yt_app_id:
        res1 = _run_launch_test(
            yt_exe,
            ["--profile-directory=Default", f"--app-id={yt_app_id}", f"--app-launch-url-for-shortcuts-menu-item={test_url}"],
            "Variant A: --app-launch-url-for-shortcuts-menu-item=<url>",
            _list_brave_windows(),
        )
        launch_results.append(res1)
        time.sleep(1.0)
        res2 = _run_launch_test(
            yt_exe,
            ["--profile-directory=Default", f"--app-id={yt_app_id}", test_url],
            "Variant B: plain extra <url> argument",
            _list_brave_windows(),
        )
        launch_results.append(res2)

    # Distinguishability check
    aumids = {w["aumid"] for w in wins if w["aumid"] and not w["aumid"].startswith("ERR")}
    app_ids_in_cmd = {
        m.group(1)
        for w in wins
        for m in [re.search(r"--app-id=([a-z0-9]+)", w["cmdline"], re.I)]
        if m
    }
    can_distinguish = len(aumids) >= 2 or len(app_ids_in_cmd) >= 2

    lines: list[str] = [
        "# Brave PWA Live Desktop Investigation",
        "",
        "## 1. Per-Monitor DPI Awareness & Scaling",
        f"- **Process DPI Awareness**: `{dpi_mode}`",
    ]
    for m in monitors:
        lines.append(f"- **Monitor {m['monitor']}**: rect=`{m['rect']}`, DPI=`{m['dpi']}`, scale=`{m['scale_pct']}%`")

    lines.extend(["", "## 2. Visible `brave.exe` & `chrome_proxy.exe` Top-Level Windows"])
    if not wins:
        lines.append("- *No visible Brave/chrome_proxy windows found.*")
    for w in wins:
        lines.extend([
            f"- **HWND `{w['hwnd']}`** | Class: `{w['class']}` | PID: `{w['pid']}`",
            f"  - Title: `{w['title']}`",
            f"  - Exe: `{w['exe']}`",
            f"  - AUMID (`System.AppUserModel.ID`): `{w['aumid']}`",
            f"  - CmdLine: `{w['cmdline']}`",
        ])
    lines.append(
        f"- **Track-change identification verdict**: Distinct AUMIDs observed=`{sorted(aumids)}`, "
        f"`--app-id` values in cmdline=`{sorted(app_ids_in_cmd)}` -> "
        f"**{'YES, distinguishable by AUMID/cmdline regardless of title' if can_distinguish else 'NO / NOT OBSERVED (check if PWAs share brave.exe process/AUMID)'}**."
    )

    lines.extend(["", "## 3. SMTC Sessions & Window Matching"])
    if not smtc_sessions:
        lines.append("- *No active SMTC sessions found.*")
    for s in smtc_sessions:
        lines.append(
            f"- **Status**: `{s['status']}` | **Source AUMID**: `{s['source_aumid']}` | "
            f"**Title**: `{s['title']}` | **Artist**: `{s['artist']}` | "
            f"**Matched Window**: `HWND={s['matched_hwnd']}` (`{s['matched_window_title']}`, score={s['match_score']})"
        )

    lines.extend(["", "## 4. YouTube PWA Deep-Link Launch Test"])
    if not launch_results:
        lines.append("- **FAILED**: Could not find `YouTube.lnk` with `--app-id=...`.")
    for r in launch_results:
        lines.extend([
            f"### {r['label']}",
            f"- Command: `{r['cmd']}`",
            f"- Window count: before=`{r['count_before']}`, after=`{r['count_after']}`",
            f"- Reused existing window (title changed): `{r['reused_title_changes']}`",
            f"- New windows spawned: `{r['new_windows']}`",
        ])

    confirmed: list[str] = [f"DPI awareness active ({dpi_mode}) across {len(monitors)} monitor(s)."]
    failed: list[str] = []
    unknown: list[str] = []
    if wins:
        confirmed.append(f"Enumerated {len(wins)} visible Brave/chrome_proxy window(s).")
    else:
        failed.append("No visible Brave/chrome_proxy windows detected.")
    if smtc_sessions:
        confirmed.append(f"Captured {len(smtc_sessions)} SMTC session(s) with human-readable status.")
    else:
        failed.append("No SMTC sessions returned.")
    for r in launch_results:
        if r["reused_title_changes"]:
            confirmed.append(f"{r['label']} REUSED existing window: {r['reused_title_changes']}")
        elif r["new_windows"]:
            confirmed.append(f"{r['label']} SPAWNED new window: {r['new_windows']}")
        else:
            unknown.append(f"{r['label']} produced neither a title change nor a new window within 6s.")

    lines.extend(["", "## 5. SUMMARY", "### Confirmed"])
    lines.extend([f"- {c}" for c in confirmed] or ["- None"])
    lines.append("### Failed")
    lines.extend([f"- {f}" for f in failed] or ["- None"])
    lines.append("### Unknown")
    lines.extend([f"- {u}" for u in unknown] or ["- None"])

    OUT_MD.parent.mkdir(parents=True, exist_ok=True)
    OUT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nWrote investigation report to: {OUT_MD}")


if __name__ == "__main__":
    main()
