"""Global hotkey wake fallback (Win32 RegisterHotKey).

Used only when Porcupine cannot start (missing key/.ppn or init error).  The
hotkey opens the same local capture window as a wake event; it never causes a
cloud-STT wake scan.
"""

import ctypes
import ctypes.wintypes  # Python 3.13 does not import this implicitly
import sys
import threading
from typing import Callable, Optional

from ..events import LOG

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008

_VK: dict[str, int] = {
    "space": 0x20,
    "tab": 0x09,
    "enter": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
}
for _c in "abcdefghijklmnopqrstuvwxyz":
    _VK[_c] = ord(_c.upper())
for _c in "0123456789":
    _VK[_c] = ord(_c)
for _i in range(1, 25):
    _VK[f"f{_i}"] = 0x6F + _i


def _parse_combination(combination: str) -> tuple[int, int]:
    mods = 0
    key: Optional[int] = None
    for raw in str(combination).lower().replace(" ", "").split("+"):
        if raw in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif raw == "alt":
            mods |= MOD_ALT
        elif raw == "shift":
            mods |= MOD_SHIFT
        elif raw in ("win", "windows", "meta"):
            mods |= MOD_WIN
        elif raw in _VK:
            key = _VK[raw]
        else:
            raise ValueError(f"unknown hotkey token: {raw!r}")
    if key is None:
        raise ValueError(f"hotkey has no key: {combination!r}")
    return mods, key


class HotkeyWake:
    """RegisterHotKey wrapper with a background message pump."""

    _next_id = 0xB000

    def __init__(self, combination: str, callback: Callable[[], None]) -> None:
        self.combination = combination
        self._callback = callback
        self._thread: Optional[threading.Thread] = None
        self._thread_id: Optional[int] = None
        self._stop = False
        self._registered = False
        self.error = ""

    @property
    def registered(self) -> bool:
        return self._registered

    def start(self) -> bool:
        if sys.platform != "win32":
            self.error = "not_windows"
            return False
        if self._thread and self._thread.is_alive():
            return self._registered
        try:
            _parse_combination(self.combination)
        except ValueError as exc:
            self.error = str(exc)
            LOG.warning(f"Hotkey wake: {exc}")
            return False

        self._stop = False
        self._thread = threading.Thread(target=self._run, name="BugguHotkey", daemon=True)
        self._thread.start()
        self._thread.join(timeout=1.0)
        if not self._registered and not self.error:
            self.error = "register_failed"
        return self._registered

    def _run(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._thread_id = int(kernel32.GetCurrentThreadId())

        try:
            mods, vk = _parse_combination(self.combination)
        except ValueError as exc:
            self.error = str(exc)
            LOG.warning(f"Hotkey wake: {exc}")
            return

        hotkey_id = HotkeyWake._next_id
        HotkeyWake._next_id += 1
        if not user32.RegisterHotKey(None, hotkey_id, mods, vk):
            err = ctypes.get_last_error()
            self.error = f"register_failed:{err}"
            LOG.warning(
                f"Hotkey wake: RegisterHotKey({self.combination}) failed "
                f"(error {err}); another app may own it."
            )
            return

        self._registered = True
        LOG.info(f"Hotkey wake: registered {self.combination} (id={hotkey_id}).")
        msg = ctypes.wintypes.MSG()
        try:
            while not self._stop:
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret in (0, -1):
                    break
                if msg.message == WM_HOTKEY:
                    LOG.info(f"Hotkey wake: {self.combination} pressed.")
                    try:
                        self._callback()
                    except Exception as exc:  # noqa: BLE001 - callback must not kill pump
                        LOG.error(f"Hotkey wake callback error: {exc}")
        except Exception as exc:  # noqa: BLE001 - report instead of dying silently
            self.error = f"pump_error:{type(exc).__name__}"
            LOG.error(f"Hotkey wake: message pump died ({exc}); hotkey disabled.")
        finally:
            user32.UnregisterHotKey(None, hotkey_id)
            self._registered = False
            LOG.info(f"Hotkey wake: unregistered {self.combination}.")

    def stop(self) -> None:
        self._stop = True
        if self._thread_id and sys.platform == "win32":
            try:
                ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None
