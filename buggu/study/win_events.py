"""Win32 event-driven detectors for Study Mode:

- SetWinEventHook (WINEVENT_OUTOFCONTEXT) on a dedicated GetMessage/DispatchMessage thread
  for EVENT_SYSTEM_FOREGROUND, filtered EVENT_OBJECT_NAMECHANGE, and EVENT_SYSTEM_MINIMIZEEND.
- UWP ApplicationFrameWindow child resolution + process/exe/AUMID (via buggu.pwa_identity).
- 300ms debounce, UnhookWinEvent on shutdown, and watchdog thread if hook thread dies.
- SHQueryUserNotificationState (fullscreen D3D game/video detection).
- GetLastInputInfo (keyboard/mouse idle time).
"""

from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
import queue
import threading
import time
from typing import Any, Callable, Optional

import psutil
import win32gui
import win32process

from ..events import LOG
from ..pwa_identity import _get_window_aumid

# Win32 constants
WINEVENT_OUTOFCONTEXT = 0x0000
EVENT_SYSTEM_FOREGROUND = 0x0003
EVENT_SYSTEM_MINIMIZEEND = 0x0017
EVENT_OBJECT_NAMECHANGE = 0x800C
OBJID_WINDOW = 0
CHILDID_SELF = 0
WM_QUIT = 0x0012
SW_MINIMIZE = 6

# SHQueryUserNotificationState values
QUNS_NOT_PRESENT = 1
QUNS_BUSY = 2
QUNS_RUNNING_D3D_FULL_SCREEN = 3
QUNS_PRESENTATION_MODE = 4
QUNS_ACCEPTS_NOTIFICATIONS = 5
QUNS_QUIET_TIME = 6
QUNS_APP = 7

user32 = ctypes.windll.user32
shell32 = ctypes.windll.shell32

WINEVENTPROC = ctypes.WINFUNCTYPE(
    None,
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.HWND,
    wintypes.LONG,
    wintypes.LONG,
    wintypes.DWORD,
    wintypes.DWORD,
)


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def get_input_idle_seconds() -> float:
    """Return seconds since last keyboard/mouse input via GetLastInputInfo."""
    try:
        lii = _LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if not user32.GetLastInputInfo(ctypes.byref(lii)):
            return 0.0
        tick_now = ctypes.windll.kernel32.GetTickCount()
        elapsed_ms = (tick_now - lii.dwTime) & 0xFFFFFFFF
        return max(0.0, elapsed_ms / 1000.0)
    except Exception:
        return 0.0


def get_user_notification_state() -> int:
    """Return SHQueryUserNotificationState code (3 = QUNS_RUNNING_D3D_FULL_SCREEN)."""
    try:
        state = ctypes.c_int(0)
        hr = shell32.SHQueryUserNotificationState(ctypes.byref(state))
        if hr == 0:
            return int(state.value)
    except Exception:
        pass
    return QUNS_ACCEPTS_NOTIFICATIONS


def is_fullscreen_d3d() -> bool:
    """True when a fullscreen Direct3D game or video app is active."""
    st = get_user_notification_state()
    return st in (QUNS_RUNNING_D3D_FULL_SCREEN, QUNS_BUSY)


def resolve_uwp_hosted_hwnd(hwnd: int) -> int:
    """For UWP ApplicationFrameWindow, find the real hosted Windows.UI.Core.CoreWindow child."""
    try:
        cls = win32gui.GetClassName(hwnd) or ""
    except Exception:
        return hwnd
    if cls != "ApplicationFrameWindow":
        return hwnd

    hosted = [hwnd]
    _, parent_pid = win32process.GetWindowThreadProcessId(hwnd)

    def _enum_child(child_hwnd: int, _):
        try:
            _, cpid = win32process.GetWindowThreadProcessId(child_hwnd)
            if cpid and cpid != parent_pid:
                hosted[0] = child_hwnd
                return False
        except Exception:
            pass
        return True

    try:
        win32gui.EnumChildWindows(hwnd, _enum_child, None)
    except Exception:
        pass
    return hosted[0]


def inspect_hwnd(hwnd: int) -> dict[str, Any]:
    """Resolve process name, exe, AUMID, class name, and title (title is NOT persisted)."""
    if not hwnd or not win32gui.IsWindow(hwnd):
        return {"hwnd": 0, "process": "", "exe": "", "aumid": "", "class_name": "", "title": ""}
    real_hwnd = resolve_uwp_hosted_hwnd(hwnd)
    process_name = ""
    exe_path = ""
    try:
        _, pid = win32process.GetWindowThreadProcessId(real_hwnd)
        if pid:
            p = psutil.Process(pid)
            process_name = (p.name() or "").lower()
            exe_path = p.exe() or ""
    except Exception:
        pass
    try:
        aumid = _get_window_aumid(hwnd) or (_get_window_aumid(real_hwnd) if real_hwnd != hwnd else "")
    except Exception:
        aumid = ""
    try:
        class_name = win32gui.GetClassName(hwnd) or ""
    except Exception:
        class_name = ""
    try:
        title = (win32gui.GetWindowText(hwnd) or "").strip()
    except Exception:
        title = ""
    return {
        "hwnd": int(hwnd),
        "real_hwnd": int(real_hwnd),
        "process": process_name,
        "exe": exe_path,
        "aumid": aumid,
        "class_name": class_name,
        "title": title,
    }


def minimize_window_safe(hwnd: int) -> bool:
    """Reversible strict-mode action: minimize a non-Meet, non-Buggu window."""
    if not hwnd or not win32gui.IsWindow(hwnd):
        return False
    info = inspect_hwnd(hwnd)
    title_low = (info.get("title") or "").lower()
    proc_low = (info.get("process") or "").lower()
    # NEVER minimize Buggu itself or Google Meet calls
    if "buggu" in title_low or "meet.google.com" in title_low or "google meet" in title_low:
        return False
    if proc_low in ("explorer.exe", "shellexperiencehost.exe", "searchhost.exe"):
        return False
    try:
        user32.ShowWindow(hwnd, SW_MINIMIZE)
        return True
    except Exception:
        return False


class WinEventMonitor:
    """Manages SetWinEventHook on a dedicated Win32 message-loop thread with 300ms debounce."""

    def __init__(
        self,
        on_foreground: Callable[[dict[str, Any]], None],
        debounce_s: float = 0.30,
        target_loop: Optional[asyncio.AbstractEventLoop] = None,
    ) -> None:
        self.on_foreground = on_foreground
        self.debounce_s = debounce_s
        self.target_loop = target_loop

        self._running = False
        self._hook_thread: Optional[threading.Thread] = None
        self._worker_thread: Optional[threading.Thread] = None
        self._watchdog_thread: Optional[threading.Thread] = None
        self._hook_thread_id: int = 0
        self._hooks: list[int] = []
        self._cb_refs: list[Any] = []  # strong refs so GC never collects WINEVENTPROC
        self._raw_q: queue.SimpleQueue[tuple[int, int]] = queue.SimpleQueue()
        self._current_fg_hwnd: int = 0

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._start_hook_thread()
        self._worker_thread = threading.Thread(target=self._debounce_worker, name="BugguWinEventWorker", daemon=True)
        self._worker_thread.start()
        self._watchdog_thread = threading.Thread(target=self._watchdog_loop, name="BugguWinEventWatchdog", daemon=True)
        self._watchdog_thread.start()

    def stop(self) -> None:
        self._running = False
        if self._hook_thread_id:
            try:
                user32.PostThreadMessageW(self._hook_thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass
        self._raw_q.put((0, 0))

    def _start_hook_thread(self) -> None:
        ready = threading.Event()
        self._hook_thread = threading.Thread(
            target=self._hook_loop, args=(ready,), name="BugguWinEventHook", daemon=True
        )
        self._hook_thread.start()
        ready.wait(timeout=2.0)

    def _hook_loop(self, ready: threading.Event) -> None:
        self._hook_thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
        self._hooks = []
        self._cb_refs = []

        @WINEVENTPROC
        def _win_event_cb(hWinEventHook, event, hwnd, idObject, idChild, dwEventThread, dwmsEventTime):
            # Tiny callback: filter & enqueue only
            if not hwnd:
                return
            if event == EVENT_OBJECT_NAMECHANGE:
                if idObject != OBJID_WINDOW or idChild != CHILDID_SELF:
                    return
                if hwnd != self._current_fg_hwnd:
                    return
            elif event == EVENT_SYSTEM_FOREGROUND:
                self._current_fg_hwnd = int(hwnd)
            self._raw_q.put((int(event), int(hwnd)))

        self._cb_refs.append(_win_event_cb)

        for ev_min, ev_max in (
            (EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND),
            (EVENT_SYSTEM_MINIMIZEEND, EVENT_SYSTEM_MINIMIZEEND),
            (EVENT_OBJECT_NAMECHANGE, EVENT_OBJECT_NAMECHANGE),
        ):
            hk = user32.SetWinEventHook(ev_min, ev_max, 0, _win_event_cb, 0, 0, WINEVENT_OUTOFCONTEXT)
            if hk:
                self._hooks.append(hk)

        try:
            self._current_fg_hwnd = int(user32.GetForegroundWindow() or 0)
        except Exception:
            self._current_fg_hwnd = 0

        ready.set()
        msg = wintypes.MSG()
        while self._running:
            res = user32.GetMessageW(ctypes.byref(msg), 0, 0, 0)
            if res <= 0:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        for hk in self._hooks:
            try:
                user32.UnhookWinEvent(hk)
            except Exception:
                pass
        self._hooks.clear()
        self._cb_refs.clear()

    def _debounce_worker(self) -> None:
        pending_hwnd = 0
        deadline = 0.0
        while self._running:
            timeout = max(0.05, deadline - time.monotonic()) if pending_hwnd else 0.5
            try:
                ev, hwnd = self._raw_q.get(timeout=timeout)
                if not self._running:
                    break
                if hwnd:
                    pending_hwnd = hwnd
                    deadline = time.monotonic() + self.debounce_s
            except queue.Empty:
                pass

            if pending_hwnd and time.monotonic() >= deadline:
                hwnd_to_emit = pending_hwnd
                pending_hwnd = 0
                try:
                    info = inspect_hwnd(hwnd_to_emit)
                    info["fullscreen_d3d"] = is_fullscreen_d3d()
                    info["idle_s"] = get_input_idle_seconds()
                    if self.target_loop and not self.target_loop.is_closed():
                        self.target_loop.call_soon_threadsafe(self.on_foreground, info)
                    else:
                        self.on_foreground(info)
                except Exception as exc:
                    LOG.warning(f"WinEventMonitor emit error: {exc}")

    def _watchdog_loop(self) -> None:
        while self._running:
            time.sleep(5.0)
            if not self._running:
                break
            if self._hook_thread is None or not self._hook_thread.is_alive():
                LOG.warning("WinEventHook thread died; re-installing hook.")
                self._start_hook_thread()
