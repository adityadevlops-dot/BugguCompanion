"""Focus-guarded PyAutoGUI/OCR/keyboard fallback wrapper (AUMID check + AttachThreadInput + wait_until)."""

import time
from typing import Optional

import pyautogui
import pyperclip
import win32api
import win32con
import win32gui
import win32process

from . import pwa_identity
from .events import LOG

pyautogui.FAILSAFE = False


def _attach_focus(hwnd: int) -> bool:
    """Bring `hwnd` to the foreground, working around Windows' foreground lock.

    Measured on this machine: the plain ``SetForegroundWindow`` call fails with
    "No error message is available" when Buggu is not the foreground process,
    and the old code still returned True, so callers believed focus had moved
    when it had not.  That made the in-window YouTube search abort and fall back
    to spawning a new window — the exact bug this path exists to prevent.

    Attaching to both the current foreground thread *and* the target's thread is
    what makes this reliable; ``SwitchToThisWindow`` is kept as a last resort
    because it is one of the few calls Windows still allows from a background
    process.
    """
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)

        cur_tid = win32api.GetCurrentThreadId()
        fg_hwnd = win32gui.GetForegroundWindow()
        fg_tid = win32process.GetWindowThreadProcessId(fg_hwnd)[0] if fg_hwnd else 0
        target_tid = win32process.GetWindowThreadProcessId(hwnd)[0]

        attached: list[int] = []
        for tid in {fg_tid, target_tid}:
            if tid and tid != cur_tid:
                win32process.AttachThreadInput(cur_tid, tid, True)
                attached.append(tid)
        try:
            win32gui.BringWindowToTop(hwnd)
            try:
                win32gui.SetForegroundWindow(hwnd)
            except Exception as exc:  # noqa: BLE001 - fall through to SwitchToThisWindow
                LOG.warning(f"FALLBACK_UI_GUARD: SetForegroundWindow failed ({exc}); trying SwitchToThisWindow")
                win32gui.SwitchToThisWindow(hwnd, True)
        finally:
            for tid in attached:
                try:
                    win32process.AttachThreadInput(cur_tid, tid, False)
                except Exception:  # noqa: BLE001 - detaching must not mask the result
                    pass
        return True
    except Exception as exc:
        LOG.warning(f"FALLBACK_UI_GUARD: AttachThreadInput focus failed for HWND {hwnd}: {exc}")
        return False



def ensure_foreground_aumid(target_aumid: str, pwa_key: Optional[str] = None, timeout: float = 1.5) -> tuple[bool, str]:
    """Confirm foreground window's System.AppUserModel.ID equals `target_aumid`; else focus via AttachThreadInput or ABORT."""
    if not target_aumid:
        LOG.warning("FALLBACK_UI_GUARD ABORTED: Missing target AUMID.")
        return False, "window focus nahi mila"

    if pwa_identity.is_foreground_aumid(target_aumid):
        return True, "ok"

    # Try locating target window by AUMID and focusing via AttachThreadInput
    target_hwnd: Optional[int] = None
    if pwa_key:
        w = pwa_identity.pick_target_window(pwa_key)
        if w:
            target_hwnd = w["hwnd"]
    if target_hwnd is None:
        for w in pwa_identity.list_windows():
            if w["aumid"].lower() == target_aumid.lower():
                target_hwnd = w["hwnd"]
                break

    if target_hwnd is not None:
        _attach_focus(target_hwnd)
        ok = pwa_identity.wait_until(
            lambda: pwa_identity.is_foreground_aumid(target_aumid),
            timeout=timeout,
            interval=0.1,
        )
        if ok:
            return True, "ok"

    LOG.warning(f"FALLBACK_UI_GUARD ABORTED: Foreground AUMID != {target_aumid}")
    return False, "window focus nahi mila"


def guarded_click(x: int, y: int, target_aumid: str, pwa_key: Optional[str] = None, double: bool = False) -> tuple[bool, str]:
    LOG.warning(f"FALLBACK_UI_GUARD: guarded_click({x}, {y}, double={double}) on {target_aumid}")
    ok, msg = ensure_foreground_aumid(target_aumid, pwa_key=pwa_key)
    if not ok:
        return False, msg
    if double:
        pyautogui.doubleClick(int(x), int(y))
    else:
        pyautogui.click(int(x), int(y))
    return True, "ok"


def guarded_press(key: str, target_aumid: str, pwa_key: Optional[str] = None) -> tuple[bool, str]:
    LOG.warning(f"FALLBACK_UI_GUARD: guarded_press({key!r}) on {target_aumid}")
    ok, msg = ensure_foreground_aumid(target_aumid, pwa_key=pwa_key)
    if not ok:
        return False, msg
    pyautogui.press(key)
    return True, "ok"


def guarded_hotkey(keys: tuple[str, ...], target_aumid: str, pwa_key: Optional[str] = None) -> tuple[bool, str]:
    LOG.warning(f"FALLBACK_UI_GUARD: guarded_hotkey({keys}) on {target_aumid}")
    ok, msg = ensure_foreground_aumid(target_aumid, pwa_key=pwa_key)
    if not ok:
        return False, msg
    pyautogui.hotkey(*keys)
    return True, "ok"


def guarded_type_and_submit(
    text: str,
    target_aumid: str,
    pwa_key: Optional[str] = None,
    clicked_input: bool = False,
    press_enter: bool = True,
) -> tuple[bool, str]:
    """Re-verify foreground AUMID before Ctrl+A (only if clicked_input), before paste, and before Enter."""
    LOG.warning(f"FALLBACK_UI_GUARD: guarded_type_and_submit(len={len(text)}, clicked_input={clicked_input}) on {target_aumid}")
    ok, msg = ensure_foreground_aumid(target_aumid, pwa_key=pwa_key)
    if not ok:
        return False, msg

    if clicked_input:
        if not pwa_identity.is_foreground_aumid(target_aumid):
            return False, "window focus nahi mila"
        pyautogui.hotkey("ctrl", "a")

    # Re-check immediately before pasting text
    if not pwa_identity.is_foreground_aumid(target_aumid):
        LOG.warning("FALLBACK_UI_GUARD ABORTED: Focus lost before typing.")
        return False, "window focus nahi mila"
    pyperclip.copy(text)
    pyautogui.hotkey("ctrl", "v")

    if press_enter:
        time.sleep(0.12)
        # Re-check immediately before Enter
        if not pwa_identity.is_foreground_aumid(target_aumid):
            LOG.warning("FALLBACK_UI_GUARD ABORTED: Focus lost before Enter.")
            return False, "window focus nahi mila"
        pyautogui.press("enter")

    return True, "ok"
