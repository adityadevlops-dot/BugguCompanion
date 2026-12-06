"""Audio ducking via pycaw (excludes Buggu's own PID) with safe restore."""

import os
import threading
import time

import comtypes
from pycaw.pycaw import AudioUtilities, ISimpleAudioVolume

from .config import DUCK_VOLUME_LEVEL
from .events import LOG


class AudioDucker:
    """Ducks other Windows audio sessions on wake and restores them in finally/watchdog."""

    def __init__(self, duck_level: float = DUCK_VOLUME_LEVEL) -> None:
        self.duck_level = max(0.05, min(0.5, duck_level))
        self._lock = threading.Lock()
        self._saved_volumes: dict[int, float] = {}
        self._my_pid = os.getpid()
        self.is_ducked = False
        self.ducked_at = 0.0

    def duck(self) -> None:
        with self._lock:
            if self.is_ducked:
                return
            try:
                comtypes.CoInitialize()
                sessions = AudioUtilities.GetAllSessions()
                for s in sessions:
                    proc = s.Process
                    if proc is None or proc.pid == self._my_pid:
                        continue
                    vol_iface = s._ctl.QueryInterface(ISimpleAudioVolume)
                    cur = float(vol_iface.GetMasterVolume())
                    if cur > self.duck_level:
                        self._saved_volumes[proc.pid] = cur
                        vol_iface.SetMasterVolume(self.duck_level, None)
                self.is_ducked = True
                self.ducked_at = time.monotonic()
                if self._saved_volumes:
                    LOG.info(f"DUCK: Lowered {len(self._saved_volumes)} session(s) to {int(self.duck_level * 100)}%")
            except Exception as exc:
                LOG.warning(f"DUCK error: {exc}")
            finally:
                try:
                    comtypes.CoUninitialize()
                except Exception:
                    pass

    def restore(self) -> None:
        with self._lock:
            if not self.is_ducked and not self._saved_volumes:
                return
            try:
                comtypes.CoInitialize()
                sessions = AudioUtilities.GetAllSessions()
                for s in sessions:
                    proc = s.Process
                    if proc is None:
                        continue
                    if proc.pid in self._saved_volumes:
                        vol_iface = s._ctl.QueryInterface(ISimpleAudioVolume)
                        vol_iface.SetMasterVolume(self._saved_volumes[proc.pid], None)
                if self._saved_volumes:
                    LOG.info(f"DUCK: Restored {len(self._saved_volumes)} session(s)")
            except Exception as exc:
                LOG.warning(f"DUCK restore error: {exc}")
            finally:
                self._saved_volumes.clear()
                self.is_ducked = False
                self.ducked_at = 0.0
                try:
                    comtypes.CoUninitialize()
                except Exception:
                    pass
