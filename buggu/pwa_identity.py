"""Single source of truth for Brave PWAs: .lnk discovery, AUMID matching, SMTC mapping, and spawn tracking."""

import asyncio
import ctypes
import json
import os
from pathlib import Path
import re
import subprocess
import time
from typing import Any, Callable, Optional

import pythoncom
from rapidfuzz import fuzz
import win32com.client
from win32com.propsys import propsys, pscon
import win32gui

from .config import DATA_DIR
from .events import LOG

_APP_ID_RE = re.compile(r"^[a-p]{32}$")
_SPAWNED_FILE = DATA_DIR / "spawned_pwas.json"
_CACHE: dict[str, dict[str, Any]] = {}

# `Get-StartApps` is a PowerShell round trip measured at 1.6 s on this machine and
# it runs on every cold `discover_pwas()`, which put ~1.8 s in front of the first
# "play this song" after a restart.  Installed PWAs change only when the user
# installs or removes one, so the mapping is cached on disk for a day.
_START_APPS_CACHE_FILE = DATA_DIR / "start_apps_cache.json"
_START_APPS_TTL_S = 24 * 3600.0


def _load_start_apps_cache() -> Optional[list[dict[str, str]]]:
    try:
        raw = _START_APPS_CACHE_FILE.read_text(encoding="utf-8")
        data = json.loads(raw)
        if float(data.get("ts") or 0.0) + _START_APPS_TTL_S < time.time():
            return None
        items = data.get("items")
        return items if isinstance(items, list) else None
    except Exception:
        return None


def _save_start_apps_cache(items: list[dict[str, str]]) -> None:
    try:
        _START_APPS_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _START_APPS_CACHE_FILE.write_text(
            json.dumps({"ts": time.time(), "items": items}, indent=2), encoding="utf-8"
        )
    except Exception as exc:  # noqa: BLE001 - a cache write must never break discovery
        LOG.warning(f"Could not write Start-Apps cache: {exc}")


def _start_apps() -> list[dict[str, str]]:
    """Return Start Menu apps, cached on disk; falls back to live scan."""
    cached = _load_start_apps_cache()
    if cached is not None:
        return cached
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", "Get-StartApps | ConvertTo-Json -Compress"],
            text=True,
            timeout=5,
        )
        items = json.loads(out or "[]")
        rows = [items] if isinstance(items, dict) else (items or [])
        rows = [r for r in rows if isinstance(r, dict)]
        _save_start_apps_cache(rows)
        return rows
    except Exception as exc:
        LOG.warning(f"Get-StartApps scan warning in pwa_identity: {exc}")
        return []



def enable_per_monitor_dpi() -> str:
    """Enable Per-Monitor V2 DPI awareness at startup."""
    try:
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return "PER_MONITOR_AWARE_V2"
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return "PROCESS_PER_MONITOR_DPI_AWARE"
    except Exception as exc:
        return f"DPI_UNAVAILABLE ({exc})"


def wait_until(condition: Callable[[], Any], timeout: float = 6.0, interval: float = 0.15) -> Any:
    """Poll `condition()` until truthy or `timeout` seconds elapse (no fixed sleeps)."""
    deadline = time.monotonic() + timeout
    while True:
        val = condition()
        if val:
            return val
        if time.monotonic() >= deadline:
            return None
        time.sleep(min(interval, max(0.02, deadline - time.monotonic())))


def _get_window_aumid(hwnd: int) -> str:
    try:
        ps = propsys.SHGetPropertyStoreForWindow(hwnd, propsys.IID_IPropertyStore)
        val = ps.GetValue(pscon.PKEY_AppUserModel_ID).GetValue()
        return str(val or "").strip()
    except Exception:
        return ""


def _all_top_windows() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    def _cb(hwnd: int, _):
        try:
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            if not title:
                return True
            visible = bool(win32gui.IsWindowVisible(hwnd))
            if not visible:
                return True
            aumid = _get_window_aumid(hwnd)
            rows.append({
                "hwnd": int(hwnd),
                "title": title,
                "visible": visible,
                "minimized": bool(win32gui.IsIconic(hwnd)),
                "z_order": len(rows),
                "aumid": aumid,
            })
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_cb, None)
    except Exception as exc:
        LOG.warning(f"EnumWindows error in pwa_identity: {exc}")
    return rows


def discover_pwas(force: bool = False) -> dict[str, dict[str, Any]]:
    """Parse Taskbar & Start Menu Brave Apps .lnk files, validate app-ids, and confirm live AUMIDs."""
    global _CACHE
    if _CACHE and not force:
        return _CACHE

    appdata = Path(os.environ.get("APPDATA", ""))
    dirs = [
        appdata / "Microsoft" / "Internet Explorer" / "Quick Launch" / "User Pinned" / "TaskBar",
        appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Brave Apps",
    ]
    found: dict[str, dict[str, Any]] = {}

    pythoncom.CoInitialize()
    try:
        shell = win32com.client.Dispatch("WScript.Shell")
        for d in dirs:
            if not d.exists():
                continue
            for lnk in sorted(d.glob("*.lnk")):
                name = lnk.stem.strip()
                key = name.lower()
                if not name or key in found:
                    continue
                sc = None
                try:
                    sc = shell.CreateShortCut(str(lnk))
                    target = str(sc.TargetPath or "").strip()
                    args = str(sc.Arguments or "").strip()
                except Exception as exc:
                    LOG.warning(f"Failed to parse shortcut {lnk}: {exc}")
                    continue
                finally:
                    if sc is not None:
                        del sc
                if "chrome_proxy.exe" not in target.lower():
                    continue
                m_id = re.search(r"--app-id=([^\s\"']+)", args, re.I)
                if not m_id:
                    continue
                app_id = m_id.group(1).strip()
                if not _APP_ID_RE.match(app_id):
                    LOG.warning(f"PWA '{name}' has invalid app-id '{app_id}' (expected ^[a-p]{{32}}$) in {lnk}")
                m_prof = re.search(r"--profile-directory=([^\s\"']+)", args, re.I)
                profile_dir = m_prof.group(1).strip() if m_prof else "Default"
                expected_aumid = f"Brave._crx_{app_id}"
                found[key] = {
                    "name": name,
                    "key": key,
                    "app_id": app_id,
                    "id_valid": bool(_APP_ID_RE.match(app_id)),
                    "profile_directory": profile_dir,
                    "exe": target,
                    "launch_cmd": [target, f"--profile-directory={profile_dir}", f"--app-id={app_id}"],
                    "aumid": expected_aumid,
                    "lnk_path": str(lnk),
                    "confirmed_live": False,
                }
    finally:
        shell = None
        pythoncom.CoUninitialize()

    # Map real Windows AUMIDs from Get-StartApps (Windows shortens 32-char Chrome IDs to fit AUMID limits)
    start_apps = _start_apps()

    for key, info in found.items():
        aid = info["app_id"].lower()
        for sa in start_apps:
            sa_name = (sa.get("Name") or "").strip().lower()
            sa_id = (sa.get("AppID") or "").strip()
            sa_low = sa_id.lower()
            if sa_low.startswith("brave._crx_") and (
                sa_name == key or (aid[:10] in sa_low and aid[-10:] in sa_low)
            ):
                info["aumid"] = sa_id
                break

    # Confirm derived/StartApps AUMIDs against live windows (log any mismatch)
    live_wins = _all_top_windows()
    live_aumids = {w["aumid"].lower(): w for w in live_wins if w["aumid"]}
    for key, info in found.items():
        if info["aumid"].lower() in live_aumids:
            info["confirmed_live"] = True
        else:
            # Check if a live Brave window has the PWA name in title but a different AUMID
            for w in live_wins:
                if info["name"].lower() in w["title"].lower() and w["aumid"].lower().startswith("brave._crx_"):
                    if w["aumid"].lower() != info["aumid"].lower():
                        LOG.warning(
                            f"PWA AUMID mismatch for '{info['name']}': derived={info['aumid']} vs live={w['aumid']}"
                        )

    _CACHE = found
    return found


def list_windows(pwa: Optional[str] = None) -> list[dict[str, Any]]:
    """List live top-level PWA windows identified strictly by System.AppUserModel.ID."""
    pwas = discover_pwas()
    aumid_to_pwa = {info["aumid"].lower(): key for key, info in pwas.items()}
    target_key = pwa.lower().strip() if pwa else None
    out: list[dict[str, Any]] = []
    for w in _all_top_windows():
        matched_pwa = aumid_to_pwa.get(w["aumid"].lower())
        if not matched_pwa:
            continue
        if target_key and matched_pwa != target_key:
            continue
        out.append({**w, "pwa": matched_pwa})
    return out


async def _read_smtc_async() -> list[dict[str, Any]]:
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
    sessions: list[dict[str, Any]] = []
    for s in mgr.get_sessions():
        info = s.get_playback_info()
        st_int = int(info.playback_status)
        props = await s.try_get_media_properties_async()
        sessions.append({
            "source_aumid": (s.source_app_user_model_id or "").strip(),
            "status": status_names.get(st_int, f"UNKNOWN_{st_int}"),
            "title": (props.title or "").strip() if props else "",
            "artist": (props.artist or "").strip() if props else "",
        })
    return sessions


def map_smtc_sessions() -> list[dict[str, Any]]:
    """Map SMTC sessions to discovered PWAs by AUMID; parent Brave AUMID maps to 'brave_tab'."""
    pwas = discover_pwas()
    aumid_to_pwa = {info["aumid"].lower(): key for key, info in pwas.items()}
    try:
        raw = asyncio.run(_read_smtc_async())
    except RuntimeError:
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            raw = pool.submit(lambda: asyncio.run(_read_smtc_async())).result(timeout=4.0)
    except Exception as exc:
        LOG.warning(f"SMTC read failed: {exc}")
        return []

    mapped: list[dict[str, Any]] = []
    for s in raw:
        sa = s["source_aumid"].lower()
        if sa in aumid_to_pwa:
            target = aumid_to_pwa[sa]
        elif sa.startswith("brave."):
            target = "brave_tab"
        else:
            target = "other"
        mapped.append({**s, "pwa": target})
    return mapped


def _load_spawned() -> dict[str, list[int]]:
    if not _SPAWNED_FILE.exists():
        return {}
    try:
        return json.loads(_SPAWNED_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_spawned(data: dict[str, list[int]]) -> None:
    _SPAWNED_FILE.parent.mkdir(parents=True, exist_ok=True)
    _SPAWNED_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _prune_spawned(pwa_key: str) -> list[int]:
    data = _load_spawned()
    live_hwnds = {w["hwnd"] for w in list_windows(pwa_key)}
    kept = [h for h in data.get(pwa_key, []) if h in live_hwnds]
    if kept != data.get(pwa_key, []):
        data[pwa_key] = kept
        _save_spawned(data)
    return kept


def can_auto_close(hwnd: int) -> bool:
    """Only HWNDs spawned by Buggu itself may ever be closed automatically."""
    data = _load_spawned()
    return any(int(hwnd) in hwnds for hwnds in data.values())


def get_spawned_windows(pwa_name: str) -> list[int]:
    return _prune_spawned(pwa_name.lower().strip())


def record_spawned_window(pwa_name: str, hwnd: int) -> None:
    key = pwa_name.lower().strip()
    data = _load_spawned()
    lst = data.get(key, [])
    if int(hwnd) not in lst:
        lst.append(int(hwnd))
    data[key] = lst
    _save_spawned(data)


def close_window_if_spawned(hwnd: int) -> bool:
    """Close `hwnd` with WM_CLOSE ONLY if it is in the Buggu-spawned set."""
    import win32con

    if not can_auto_close(hwnd):
        LOG.warning(f"Refused auto-close on non-Buggu-spawned HWND {hwnd}.")
        return False
    try:
        win32gui.PostMessage(int(hwnd), win32con.WM_CLOSE, 0, 0)
        return True
    except Exception as exc:
        LOG.warning(f"WM_CLOSE failed for HWND {hwnd}: {exc}")
        return False


def is_foreground_aumid(expected_aumid: str) -> bool:
    """Check if the foreground HWND's System.AppUserModel.ID matches `expected_aumid`."""
    try:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return False
        return _get_window_aumid(hwnd).lower() == expected_aumid.lower().strip()
    except Exception:
        return False


def launch_pwa(pwa_name: str, timeout: float = 6.0) -> Optional[dict[str, Any]]:
    """Snapshot windows, launch PWA from .lnk command, wait_until new HWND appears, and persist it."""
    pwas = discover_pwas()
    key = pwa_name.lower().strip()
    info = pwas.get(key)
    if not info:
        LOG.warning(f"PWA '{pwa_name}' not found in discovered Brave PWAs.")
        return None

    before_hwnds = {w["hwnd"] for w in list_windows(key)}
    subprocess.Popen(info["launch_cmd"])

    def _new_win():
        for w in list_windows(key):
            if w["hwnd"] not in before_hwnds:
                return w
        return None

    spawned = wait_until(_new_win, timeout=timeout, interval=0.15)
    if spawned:
        data = _load_spawned()
        lst = data.get(key, [])
        if spawned["hwnd"] not in lst:
            lst.append(spawned["hwnd"])
        data[key] = lst
        _save_spawned(data)
    return spawned


def pick_target_window(pwa_name: str) -> Optional[dict[str, Any]]:
    """Order: Buggu-spawned alive -> AUMID match with PLAYING SMTC -> topmost visible -> None."""
    key = pwa_name.lower().strip()
    wins = list_windows(key)
    if not wins:
        return None

    # 1. Buggu-spawned window still alive
    spawned_hwnds = set(_prune_spawned(key))
    for w in wins:
        if w["hwnd"] in spawned_hwnds:
            return w

    # 2. Window whose AUMID matches the PWA and whose SMTC session is PLAYING
    playing = [s for s in map_smtc_sessions() if s["pwa"] == key and s["status"] == "PLAYING"]
    if playing:
        best_w = None
        best_sc = -1
        for s in playing:
            for w in wins:
                sc = fuzz.partial_ratio(s["title"].lower(), w["title"].lower()) if s["title"] else 50
                if sc > best_sc:
                    best_sc = sc
                    best_w = w
        if best_w:
            return best_w

    # 3. Topmost visible window (lowest z_order)
    wins.sort(key=lambda w: w["z_order"])
    return wins[0]


def print_selftest_pwa() -> None:
    """Print PWAs, app-ids, AUMIDs, live windows, and SMTC -> PWA mapping."""
    dpi = enable_per_monitor_dpi()
    pwas = discover_pwas(force=True)
    wins = list_windows()
    smtc = map_smtc_sessions()

    print(f"DPI Awareness: {dpi}\n")
    print("=== DISCOVERED BRAVE PWAS ===")
    print(f"{'PWA':<14} | {'App-ID (32c)':<34} | {'Valid':<5} | {'Confirmed':<9} | AUMID")
    print("-" * 110)
    for info in pwas.values():
        print(
            f"{info['name']:<14} | {info['app_id']:<34} | {str(info['id_valid']):<5} | "
            f"{str(info['confirmed_live']):<9} | {info['aumid']}"
        )

    print("\n=== LIVE PWA WINDOWS (by AUMID) ===")
    if not wins:
        print("(none visible)")
    else:
        print(f"{'HWND':<10} | {'PWA':<10} | {'Vis':<5} | {'Min':<5} | {'Z':<3} | Title")
        print("-" * 95)
        for w in wins:
            print(
                f"{w['hwnd']:<10} | {w['pwa']:<10} | {str(w['visible']):<5} | "
                f"{str(w['minimized']):<5} | {w['z_order']:<3} | {w['title'][:55]}"
            )

    print("\n=== SMTC SESSIONS -> PWA MAPPING ===")
    if not smtc:
        print("(no active SMTC sessions)")
    else:
        print(f"{'Status':<8} | {'PWA':<10} | {'Source AUMID':<40} | Title / Artist")
        print("-" * 110)
        for s in smtc:
            ta = f"{s['title']} - {s['artist']}".strip(" -")
            print(f"{s['status']:<8} | {s['pwa']:<10} | {s['source_aumid']:<40} | {ta[:45]}")
