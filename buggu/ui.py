"""Pure floating 2D full-body Buggu companion UI (borderless, transparent, native PySide6)."""

import math
from typing import Callable, Optional

from PySide6.QtCore import QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QPainter,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication, QLabel, QMenu, QVBoxLayout, QWidget

from . import memory, tools
from .config import AVATAR_PATH, USER_NAME
from .events import State
from .orchestrator import Orchestrator
from .proactive import ProactiveEngine
from .vision import VisionMonitor
from .watchdog import PipelineWatchdog


class BugguSignals(QObject):
    """Thread-safe Qt signals for observing Orchestrator state."""

    set_state = Signal(str, str)
    request_quit = Signal()


STATE_COLORS = {
    "idle": QColor("#38bdf8"),      # Cyan
    "sleeping": QColor("#64748b"),  # Calm slate (Sleep Mode)
    "degraded": QColor("#f97316"),  # Orange
    "listening": QColor("#34d399"), # Emerald
    "thinking": QColor("#f59e0b"),  # Amber
    "speaking": QColor("#ec4899"),  # Rose pink
    "followup": QColor("#a855f7"),  # Violet
    "capturing": QColor("#06b6d4"), # Teal
    "alert": QColor("#ef4444"),     # Coral red
    "study": QColor("#22d3ee"),     # Study cyan
}


class LivingBugguOrb(QWidget):
    """Borderless, transparent, full-body 2D Buggu widget draggable anywhere on screen."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedSize(172, 248)
        self._state = "idle"
        self._camera_active = False
        self._study_active = False
        self._phase = 0.0
        self._hop = 0.0
        self._hop_vel = 0.0
        self._drag_pos: Optional[QPoint] = None
        self._drag_moved = False
        self._pixmap = QPixmap(str(AVATAR_PATH))
        # Phase 1: a click is a local wake gesture (same effect as the hotkey).
        self.on_click: Optional[Callable[[], None]] = None

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(33)

    def set_state(self, state: str, detail: str = "") -> None:
        self._state = state if state in STATE_COLORS else "idle"
        self.update()

    def set_camera_active(self, active: bool) -> None:
        self._camera_active = bool(active)
        self.update()

    def set_study_active(self, active: bool, task: str = "") -> None:
        self._study_active = bool(active)
        self.update()

    def _tick(self) -> None:
        speed = 0.16 if self._state in ("listening", "speaking", "thinking", "alert") else 0.06
        if self._state == "sleeping":
            speed = 0.035
        self._phase = (self._phase + speed) % (2 * math.pi)
        if self._hop > 0.0 or self._hop_vel != 0.0:
            self._hop_vel -= 1.35
            self._hop += self._hop_vel
            if self._hop <= 0.0:
                self._hop = 0.0
                self._hop_vel = 0.0
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)

        w = self.width()
        h = self.height()
        active_key = "study" if (self._study_active and self._state == "idle") else self._state
        accent = STATE_COLORS.get(active_key, STATE_COLORS["idle"])

        bob_amp = 2.0 if self._state == "sleeping" else (4.0 if self._state == "speaking" else 2.8)
        bob_y = bob_amp * math.sin(self._phase) - self._hop

        # Subtle soft ground shadow + state under-glow beneath feet
        shadow_cx = w / 2.0
        shadow_cy = h - 14.0
        grad = QRadialGradient(shadow_cx, shadow_cy, 54.0)
        glow_alpha = 42 if self._state == "sleeping" else (95 if self._state in ("listening", "speaking", "thinking", "alert") else 65)
        grad.setColorAt(0.0, QColor(accent.red(), accent.green(), accent.blue(), glow_alpha))
        grad.setColorAt(0.55, QColor(15, 23, 42, 48))
        grad.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.setPen(Qt.NoPen)
        painter.setBrush(grad)
        painter.drawEllipse(int(shadow_cx - 56), int(shadow_cy - 11), 112, 22)

        # Draw crisp transparent full-body Buggu PNG
        if not self._pixmap.isNull():
            painter.save()
            if self._state == "sleeping":
                painter.setOpacity(0.75)
            breathe = 1.0 + 0.008 * math.sin(self._phase)
            target_h = int((h - 24) * breathe)
            scaled = self._pixmap.scaledToHeight(target_h, Qt.SmoothTransformation)
            draw_x = int((w - scaled.width()) / 2.0)
            draw_y = int((h - 14) - scaled.height() + bob_y)
            painter.drawPixmap(draw_x, draw_y, scaled)
            painter.restore()

        # Calm "Zzz" indicator while sleeping
        if self._state == "sleeping":
            painter.setPen(QColor(226, 232, 240, 200))
            painter.setFont(QFont("Segoe UI", 10, QFont.Bold))
            drift = 4.0 * math.sin(self._phase)
            painter.drawText(w - 42, int(28 - drift), "Zzz")

        # Subtle green camera-on indicator dot
        if self._camera_active:
            painter.setBrush(QColor("#10b981"))
            painter.setPen(QPen(QColor("#0f172a"), 1.8))
            painter.drawEllipse(w - 22, 10, 11, 11)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.window().frameGeometry().topLeft()
            self._drag_moved = False

    def mouseMoveEvent(self, event) -> None:
        if self._drag_pos is not None and (event.buttons() & Qt.LeftButton):
            self._drag_moved = True
            self.window().move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and not self._drag_moved:
            self._hop_vel = 7.5
            if self.on_click is not None:
                self.on_click()
        self._drag_pos = None
        self._drag_moved = False


class BugguWindow(QWidget):
    """Minimal, always-on-top Qt observer window for Buggu."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Buggu AI")
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)

        self.signals = BugguSignals()
        self.signals.set_state.connect(self._on_set_state)
        self.signals.request_quit.connect(self._request_shutdown)

        self.vision_enabled = False

        tools.register_camera_callback(self._set_camera_by_voice)
        tools.register_study_callbacks(self._start_study_mode, self._stop_study_mode)
        tools.register_shutdown_callback(lambda: self.signals.request_quit.emit())
        tools.register_capture_callback(
            lambda active: self.signals.set_state.emit(
                "capturing" if active else State.THINKING.value,
                "Capturing screen..." if active else "Reading...",
            )
        )

        self.orchestrator = Orchestrator(
            on_state_change=lambda st, txt: self.signals.set_state.emit(st.value, txt)
        )
        self.watchdog = PipelineWatchdog(self.orchestrator)
        self.vision = VisionMonitor(
            on_drowsy=self._handle_drowsy,
            on_welcome_back=self._handle_welcome_back,
            on_away=self._handle_away,
            on_looking_down=self._handle_looking_down,
            on_phone_alert=self._handle_phone_alert,
            on_yawn=self._handle_yawn,
            on_soft_check=self._handle_soft_check,
        )
        self.proactive = ProactiveEngine(
            on_proactive_message=lambda msg: self.orchestrator.post_proactive(msg),
            is_user_present=lambda: self.vision.user_present if self.vision_enabled else True,
            on_study_ended=self._on_study_ended,
            on_vision_context=lambda paper, meet: self.vision.set_context(paper_study=paper, meeting_active=meet),
        )
        self.orchestrator.set_study_utterance_handler(self.proactive.study.handle_utterance)

        self._build_ui()
        self._position_bottom_right()

        self.orchestrator.start()
        self.watchdog.start()
        self.proactive.start()

        QTimer.singleShot(
            600,
            lambda: self.orchestrator.post_proactive(
                f"Hi {USER_NAME}! I am Buggu. Just say Buggu whenever you need me!"
            ),
        )

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(2)

        self.orb = LivingBugguOrb()
        self.orb.on_click = lambda: QTimer.singleShot(
            0, lambda: self.orchestrator.post_event_wake_hotkey()
        )
        layout.addWidget(self.orb, alignment=Qt.AlignCenter)

        self.pill = QLabel("")
        self.pill.setAlignment(Qt.AlignCenter)
        self.pill.setStyleSheet(
            """
            QLabel {
                background-color: rgba(15, 23, 42, 210);
                color: #e2e8f0;
                border: 1px solid rgba(56, 189, 248, 120);
                border-radius: 10px;
                padding: 3px 10px;
                font-family: 'Segoe UI';
                font-size: 11px;
                font-weight: 600;
            }
            """
        )
        self.pill.hide()
        layout.addWidget(self.pill, alignment=Qt.AlignCenter)

    def _position_bottom_right(self) -> None:
        screen = QApplication.primaryScreen().availableGeometry()
        self.adjustSize()
        self.move(screen.right() - self.width() - 28, screen.bottom() - self.height() - 28)

    def contextMenuEvent(self, event) -> None:
        menu = QMenu(self)
        cam_act = QAction("Camera: Turn OFF" if self.vision_enabled else "Camera: Turn ON", self)
        cam_act.triggered.connect(lambda: self._set_camera_by_voice(not self.vision_enabled))
        mute_act = QAction(
            "Mute Voice" if self.orchestrator.voice_enabled else "Unmute Voice", self
        )
        mute_act.triggered.connect(self._toggle_voice)
        quit_act = QAction("Exit Buggu", self)
        quit_act.triggered.connect(self._quit_app)
        menu.addAction(cam_act)
        menu.addAction(mute_act)
        menu.addSeparator()
        menu.addAction(quit_act)
        menu.exec(event.globalPos())

    def _toggle_voice(self) -> None:
        self.orchestrator.voice_enabled = not self.orchestrator.voice_enabled

    def _set_camera_by_voice(self, enable: bool) -> str:
        self.vision_enabled = enable
        self.orb.set_camera_active(enable)
        if enable:
            self.vision.start()
            return "Camera monitoring ON kar diya hai. Ab main tumhe dekh sakti hoon!"
        self.vision.stop()
        return "Camera monitoring band kar diya hai."

    def _on_set_state(self, state: str, status_text: str) -> None:
        if state == State.IDLE.value and self.orchestrator.dsp.degraded_mode:
            self.orb.set_state(State.IDLE.value)
            self.orb.setToolTip("Buggu (no local wake engine: click the orb or press the hotkey)")
            self.pill.hide()
        else:
            self.orb.set_state(state)
            if status_text and state != State.IDLE.value:
                self.pill.setText(status_text)
                self.pill.show()
            else:
                self.pill.hide()
        self.orb.set_study_active(self.proactive.study_active, self.proactive.study_task)
        self.adjustSize()

    def _on_study_ended(self) -> None:
        if self.vision_enabled:
            self._set_camera_by_voice(False)
        self.orb.set_study_active(False, "")

    def _start_study_mode(self, task: str = "", minutes: int = 0) -> str:
        if not self.vision_enabled:
            self._set_camera_by_voice(True)
        clean_task = (task or "").strip()
        if clean_task.lower() in ("study", "study mode", "padhai", "padhna"):
            clean_task = ""
        if clean_task:
            memory.add_task(clean_task, due_time=f"{minutes}m" if minutes > 0 else "")
        res = self.proactive.study.start_session(
            goal=clean_task,
            minutes=int(minutes or 0),
            interactive_checkin=(not clean_task or int(minutes or 0) <= 0),
        )
        self.orb.set_study_active(True, clean_task)
        return res

    def _stop_study_mode(self) -> str:
        summary = self.proactive.study.abort_session()
        if self.vision_enabled:
            self._set_camera_by_voice(False)
        self.orb.set_study_active(False, "")
        if summary:
            return (
                f"Study mode band kar diya hai. Focus score: {summary.get('focus_score_pct', 0)}% "
                f"({summary.get('focused_minutes', 0)} min focused)."
            )
        return "Study mode band kar diya hai. Badhiya kaam kiya!"

    def _handle_away(self) -> None:
        if self.proactive.study_active:
            self.orchestrator.post_proactive(
                f"Oye {USER_NAME}! Screen se kahan chale gaye? Wapas padhne baitho!",
                alert=True,
            )

    def _handle_yawn(self) -> None:
        if self.proactive.study_active:
            self.orchestrator.post_proactive(
                f"Oye {USER_NAME}! Yawn mat karo, thoda paani pee lo aur focus rakho!",
                alert=True,
            )

    def _handle_looking_down(self) -> None:
        if self.proactive.study_active and self.proactive.study.session_id:
            self.proactive.study.store.log_event(
                self.proactive.study.session_id,
                self.proactive.study.clock.wall(),
                "looking_down",
                "info",
            )

    def _handle_phone_alert(self, ev: dict) -> None:
        if self.proactive.study_active:
            self.orchestrator.post_proactive(
                f"Oye {USER_NAME}! Phone mat chalao, screen par apne task par dhyan do!",
                alert=True,
            )

    def _handle_soft_check(self) -> None:
        if self.proactive.study_active:
            self.orchestrator.post_proactive(
                f"Hey {USER_NAME}, sab theek hai? Book padh rahe ho ya break chahiye?",
                alert=False,
            )

    def _handle_drowsy(self) -> None:
        pending = memory.list_tasks("pending")
        task_hint = f" Tera '{pending[0]['title']}' baaki hai!" if pending else " Focus wapas lao!"
        self.orchestrator.post_proactive(
            f"Oye {USER_NAME}! Aankh mat band kar, sona nahi hai!{task_hint}",
            alert=True,
        )

    def _handle_welcome_back(self) -> None:
        pending = memory.list_tasks("pending")
        msg = (
            f"Welcome back {USER_NAME}! Yaad hai na, '{pending[0]['title']}' complete karna hai."
            if pending
            else f"Welcome back {USER_NAME}!"
        )
        self.orchestrator.post_proactive(msg)

    def _request_shutdown(self) -> None:
        QTimer.singleShot(800, self._quit_app)

    def _quit_app(self) -> None:
        self.watchdog.stop()
        self.vision.stop()
        self.proactive.stop()
        self.orchestrator.stop()
        QApplication.quit()
