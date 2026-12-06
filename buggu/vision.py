"""VisionMonitor client: spawns isolated MediaPipe vision_worker subprocess & reads/writes socket events."""

import json
import socket
import subprocess
import sys
import threading
from typing import Callable, Optional

from .config import BASE_DIR
from .events import LOG


class VisionMonitor:
    """Manages separate-process MediaPipe vision worker over a local TCP socket."""

    def __init__(
        self,
        on_drowsy: Callable[[], None],
        on_welcome_back: Callable[[], None],
        on_state_change: Optional[Callable[[bool, bool], None]] = None,
        on_away: Optional[Callable[[], None]] = None,
        on_looking_down: Optional[Callable[[], None]] = None,
        on_phone_alert: Optional[Callable[[dict], None]] = None,
        on_yawn: Optional[Callable[[], None]] = None,
        on_soft_check: Optional[Callable[[], None]] = None,
        on_unavailable: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.on_drowsy = on_drowsy
        self.on_welcome_back = on_welcome_back
        self.on_state_change = on_state_change
        self.on_away = on_away
        self.on_looking_down = on_looking_down
        self.on_phone_alert = on_phone_alert
        self.on_yawn = on_yawn
        self.on_soft_check = on_soft_check
        self.on_unavailable = on_unavailable

        self.user_present = False
        self.vision_available = True
        self.vision_state = "ALERT"
        self._running = False
        self._proc: Optional[subprocess.Popen] = None
        self._srv: Optional[socket.socket] = None
        self._conn: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._paper_study = False
        self._meeting_active = False

    def set_context(self, *, paper_study: Optional[bool] = None, meeting_active: Optional[bool] = None) -> None:
        if paper_study is not None:
            self._paper_study = bool(paper_study)
        if meeting_active is not None:
            self._meeting_active = bool(meeting_active)
        if self._conn is not None:
            try:
                payload = json.dumps({
                    "cmd": "set_context",
                    "paper_study": self._paper_study,
                    "meeting_active": self._meeting_active,
                }) + "\n"
                self._conn.sendall(payload.encode("utf-8"))
            except Exception:
                pass

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self.vision_available = True
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(1)
        port = self._srv.getsockname()[1]

        self._proc = subprocess.Popen(
            [sys.executable, "-m", "buggu.vision_worker", "--port", str(port)],
            cwd=str(BASE_DIR),
        )
        self._thread = threading.Thread(target=self._accept_loop, name="BugguVisionClient", daemon=True)
        self._thread.start()
        LOG.info(f"VisionMonitor started vision_worker subprocess on port {port}")

    def stop(self) -> None:
        """Voice kill switch ('camera band karo'): terminates subprocess & closes socket."""
        self._running = False
        self._conn = None
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=2.0)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None
        if self._srv is not None:
            try:
                self._srv.close()
            except Exception:
                pass
            self._srv = None
        LOG.info("VisionMonitor stopped vision_worker subprocess")

    def _accept_loop(self) -> None:
        if self._srv is None:
            return
        try:
            self._srv.settimeout(5.0)
            conn, _ = self._srv.accept()
            self._conn = conn
            self.set_context()
            with conn:
                buf = ""
                while self._running:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf += chunk.decode("utf-8", errors="ignore")
                    while "\n" in buf:
                        line, buf = buf.split("\n", 1)
                        if line.strip():
                            self._handle_event(json.loads(line))
        except Exception as exc:
            if self._running:
                LOG.warning(f"VisionMonitor socket closed: {exc}")
        finally:
            self._conn = None

    def _handle_event(self, ev: dict) -> None:
        kind = ev.get("event")
        if kind == "VISION_UNAVAILABLE":
            self.vision_available = False
            if self.on_unavailable:
                self.on_unavailable(str(ev.get("reason") or "unavailable"))
        elif kind == "VISION_AVAILABLE":
            self.vision_available = True
        elif kind == "PRESENCE":
            if not self.vision_available and ev.get("presence") == "AWAY":
                return
            self.user_present = ev.get("presence") == "PRESENT"
            if not self.user_present and self.on_away:
                self.on_away()
        elif kind == "WELCOME_BACK":
            self.user_present = True
            self.on_welcome_back()
        elif kind == "VISION_STATE":
            self.vision_state = ev.get("state", "ALERT")
            LOG.info(f"VISION: {self.vision_state} (perclos={ev.get('perclos')}, reason={ev.get('reason')})")
            if self.on_state_change:
                self.on_state_change(self.user_present, self.vision_state == "DROWSY")
        elif kind == "DROWSY_ALERT":
            self.on_drowsy()
        elif kind == "YAWN_ALERT":
            if self.on_yawn:
                self.on_yawn()
        elif kind == "PHONE_ALERT":
            if self.on_phone_alert:
                self.on_phone_alert(ev)
        elif kind == "LOOKING_DOWN":
            if self.on_looking_down:
                self.on_looking_down()
        elif kind == "SOFT_CHECK":
            if self.on_soft_check:
                self.on_soft_check()
