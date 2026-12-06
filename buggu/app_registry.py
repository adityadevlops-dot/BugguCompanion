"""Windows App Registry (Start Menu + Get-StartApps) & pywin32 window manager."""

import json
import os
from pathlib import Path
import subprocess
import time
from typing import Optional

from rapidfuzz import process as fuzz_process
import win32api
import win32con
import win32gui
import win32process

from .events import LOG

_REGISTRY: dict[str, dict[str, str]] = {}


def build_app_registry(force: bool = False) -> dict[str, dict[str, str]]:
    """Index Taskbar pinned shortcuts, Brave Apps, Start Menu .lnk shortcuts, and UWP AUMIDs."""
    global _REGISTRY
    if _REGISTRY and not force:
        return _REGISTRY

    reg: dict[str, dict[str, str]] = {}
    appdata = Path(os.environ.get("APPDATA", ""))
    priority_dirs = [
        appdata / "Microsoft" / "Internet Explorer" / "Quick Launch" / "User Pinned" / "TaskBar",
        appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Brave Apps",
        appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
    ]
    for root in priority_dirs:
        if not root.exists():
            continue
        for lnk in root.rglob("*.lnk"):
            name = lnk.stem.strip()
            key = name.lower()
            if name and key not in reg:
                reg[key] = {"name": name, "type": "lnk", "target": str(lnk)}

    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", "Get-StartApps | ConvertTo-Json -Compress"],
            text=True,
            timeout=5,
        )
        items = json.loads(out or "[]")
        if isinstance(items, dict):
            items = [items]
        for item in items:
            name = (item.get("Name") or "").strip()
            appid = (item.get("AppID") or "").strip()
            if name and appid and name.lower() not in reg:
                reg[name.lower()] = {"name": name, "type": "aumid", "target": appid}
    except Exception as exc:
        LOG.warning(f"Get-StartApps scan warning: {exc}")

    _REGISTRY = reg
    LOG.info(f"AppRegistry indexed {len(_REGISTRY)} apps.")
    return _REGISTRY


def launch_registered_app(spoken_name: str, reuse_existing: bool = True) -> Optional[str]:
    """Focus an existing matching window first (if reuse_existing), else launch via .lnk or AUMID."""
    if reuse_existing:
        existing = _find_windows(spoken_name)
        if existing:
            return switch_to_window(existing[0][1])

    reg = build_app_registry()
    if not reg:
        return None
    match = fuzz_process.extractOne(spoken_name.lower().strip(), list(reg.keys()))
    if not match or match[1] < 70:
        return None
    entry = reg[match[0]]
    if reuse_existing:
        existing = _find_windows(entry["name"])
        if existing:
            return switch_to_window(existing[0][1])
    try:
        if entry["type"] == "lnk":
            os.startfile(entry["target"])
        else:
            subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{entry['target']}"])
        return f"Launched {entry['name']}."
    except Exception as exc:
        return f"Failed to launch {entry['name']}: {exc}"


def get_foreground_window_title() -> str:
    try:
        hwnd = win32gui.GetForegroundWindow()
        return win32gui.GetWindowText(hwnd) or ""
    except Exception:
        return ""


def get_pwa_metadata(app_name: str) -> dict[str, str]:
    """Read Brave PWA app-id and StartApps AUMID dynamically at runtime from .lnk & Get-StartApps."""
    reg = build_app_registry()
    key = app_name.lower().strip()
    entry = reg.get(key)
    app_id = ""
    lnk_path = ""
    if entry and entry.get("type") == "lnk":
        lnk_path = entry["target"]
        try:
            ps_cmd = (
                f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{lnk_path.replace(chr(39), chr(39)*2)}');"
                "Write-Output $s.Arguments"
            )
            args = subprocess.check_output(["powershell", "-NoProfile", "-Command", ps_cmd], text=True, timeout=4).strip()
            import re
            m = re.search(r"--app-id=([a-z0-9]+)", args, re.I)
            if m:
                app_id = m.group(1)
        except Exception:
            pass
    aumid = ""
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", "Get-StartApps | ConvertTo-Json -Compress"],
            text=True,
            timeout=5,
        )
        items = json.loads(out or "[]")
        if isinstance(items, dict):
            items = [items]
        for item in items:
            if (item.get("Name") or "").strip().lower() == key:
                aumid = (item.get("AppID") or "").strip()
                break
    except Exception:
        pass
    return {"name": app_name, "app_id": app_id, "aumid": aumid, "lnk_path": lnk_path}


def is_foreground_pwa(app_name: str) -> bool:
    """Focus guard: confirm the foreground HWND belongs to the target PWA/app (title, AUMID, or chrome_proxy)."""
    try:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return False
        title = (win32gui.GetWindowText(hwnd) or "").lower()
        key = app_name.lower().strip()
        if key in title:
            return True
        meta = get_pwa_metadata(app_name)
        try:
            from win32com.propsys import propsys, pscon
            ps = propsys.SHGetPropertyStoreForWindow(hwnd, propsys.IID_IPropertyStore)
            win_aumid = (ps.GetValue(pscon.PKEY_AppUserModel_ID).GetValue() or "").lower()
            if meta.get("aumid") and meta["aumid"].lower() == win_aumid:
                return True
        except Exception:
            pass
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if pid:
            import psutil
            proc = psutil.Process(pid)
            cmdline = " ".join(proc.cmdline()).lower()
            if meta.get("app_id") and meta["app_id"].lower() in cmdline:
                return True
    except Exception:
        pass
    return False


def list_visible_windows(limit: int = 10) -> list[str]:
    """Return titles of visible top-level windows currently on screen."""
    titles: list[str] = []

    def _cb(hwnd, _):
        if win32gui.IsWindowVisible(hwnd):
            t = (win32gui.GetWindowText(hwnd) or "").strip()
            if t and t not in ("Program Manager", "Buggu AI") and t not in titles:
                titles.append(t)

    try:
        win32gui.EnumWindows(_cb, None)
    except Exception:
        pass
    return titles[:limit]


_WINDOW_ALIASES = {
    "vs code": "visual studio code",
    "vscode": "visual studio code",
    "file explorer": "file explorer",
    "edge": "microsoft edge",
    "calc": "calculator",
    "cmd": "command prompt",
    "terminal": "windows terminal",
}


def _find_windows(title_query: str) -> list[tuple[int, str]]:
    q = title_query.lower().strip()
    queries = [q]
    if q in _WINDOW_ALIASES:
        queries.append(_WINDOW_ALIASES[q])
    matches: list[tuple[int, str]] = []

    def _cb(hwnd, _):
        try:
            if win32gui.IsWindowVisible(hwnd):
                title = win32gui.GetWindowText(hwnd) or ""
                low = title.lower()
                if title and any(pat in low for pat in queries):
                    matches.append((hwnd, title))
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_cb, None)
    except Exception:
        pass
    return matches


def _find_window(title_query: str) -> Optional[tuple[int, str]]:
    matches = _find_windows(title_query)
    return matches[0] if matches else None


def wait_for_window(title_query: str, timeout: float = 8.0, interval: float = 0.25) -> Optional[tuple[int, str]]:
    """Poll until a matching visible window exists, or return None after timeout.

    Launching a Windows app is asynchronous: `os.startfile` and
    `shell:AppsFolder` both return before the window paints.  Measured, WhatsApp
    takes ~1 s from a cold start, so a caller that asserts success immediately
    reports a chat as open that is not.  This exists so callers can verify.
    """
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        found = _find_window(title_query)
        if found:
            return found
        if time.monotonic() >= deadline:
            return None
        time.sleep(interval)


def switch_to_window(title_query: str) -> str:
    """Bring a matching window to foreground using AttachThreadInput workaround."""
    found = _find_window(title_query)
    if not found:
        return f"No open window matching '{title_query}'."
    hwnd, title = found
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        fg = win32gui.GetForegroundWindow()
        cur_tid = win32api.GetCurrentThreadId()
        fg_tid = win32process.GetWindowThreadProcessId(fg)[0] if fg else 0
        if fg_tid and fg_tid != cur_tid:
            win32process.AttachThreadInput(cur_tid, fg_tid, True)
            win32gui.SetForegroundWindow(hwnd)
            win32process.AttachThreadInput(cur_tid, fg_tid, False)
        else:
            win32gui.SetForegroundWindow(hwnd)
        return f"Switched to: {title}"
    except Exception as exc:
        return f"Could not switch to {title}: {exc}"


def _confirm_close_dialog_if_any() -> bool:
    """If an app popped up a 'Close all tabs?' / 'Exit anyway?' dialog, click Close/Yes."""
    try:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            fg = auto.GetForegroundControl()
            if not fg:
                return False
            for ctrl, _ in auto.WalkTree(fg, maxDepth=6):
                if getattr(ctrl, "ControlTypeName", "") != "ButtonControl":
                    continue
                bname = (getattr(ctrl, "Name", "") or "").lower().strip()
                if bname in ("close", "close all", "close anyway", "exit", "exit anyway", "yes", "leave", "discard"):
                    ctrl.Click()
                    return True
    except Exception:
        pass
    return False


def close_window_gracefully(title_query: str) -> str:
    """Send WM_CLOSE (and SC_CLOSE fallback), handle close confirmation dialogs, and verify closed."""
    import time

    matches = _find_windows(title_query)
    if not matches:
        return f"No open window matching '{title_query}'."
    attempted: list[str] = []
    errors: list[str] = []
    for hwnd, title in matches:
        try:
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            win32gui.PostMessage(hwnd, win32con.WM_SYSCOMMAND, win32con.SC_CLOSE, 0)
            attempted.append(title)
        except Exception as exc:
            errors.append(f"{title}: {exc}")

    if not attempted:
        return f"Failed to close '{title_query}': {'; '.join(errors)}"

    time.sleep(0.45)
    remaining = _find_windows(title_query)
    if remaining:
        if _confirm_close_dialog_if_any():
            time.sleep(0.45)
            remaining = _find_windows(title_query)

    if not remaining:
        return f"Verified closed: {', '.join(attempted[:3])}"
    rem_titles = ", ".join(t for _, t in remaining[:2])
    return f"Close bheja tha, par '{rem_titles}' abhi bhi screen par open hai (unsaved prompt ya background window ho sakti hai)."
