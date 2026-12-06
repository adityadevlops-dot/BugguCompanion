"""Watchdog thread: detects stalled audio streams or stuck states and resets pipeline."""

import threading
import time
from typing import Optional

from .config import WATCHDOG_AUDIO_STALL_SEC
from .events import Event, EventType, LOG, State
from .orchestrator import Orchestrator


class PipelineWatchdog:
    """Monitors AudioInputStream, DSPWorker, and Orchestrator state timeouts."""

    def __init__(self, orchestrator: Orchestrator) -> None:
        self.orch = orchestrator
        self._running = False
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="BugguWatchdog", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    def _loop(self) -> None:
        while self._running:
            time.sleep(1.0)
            try:
                now = time.monotonic()

                # 1. Check audio input stream health
                if self.orch.audio_in.is_open:
                    if (now - self.orch.audio_in.last_frame_ts) > WATCHDOG_AUDIO_STALL_SEC:
                        LOG.error("WATCHDOG: AudioInputStream stalled (>2.5s no frames). Reopening...")
                        self.orch.audio_in.reopen()

                # 2. Check DSP worker health
                if (now - self.orch.dsp.last_processed_ts) > (WATCHDOG_AUDIO_STALL_SEC + 1.0):
                    LOG.error("WATCHDOG: DSPWorker stalled. Restarting DSPWorker...")
                    self.orch.dsp.restart()

                # 3. Emergency state-stuck safety net (e.g. >35s in non-IDLE/non-SLEEPING/non-FOLLOWUP)
                if self.orch.state not in (State.IDLE, State.SLEEPING, State.FOLLOWUP):
                    if (now - self.orch.state_entered_at) > 35.0:
                        LOG.error(f"WATCHDOG: State {self.orch.state.value} stuck >35s. Forcing reset...")
                        self.orch.post_event(Event(EventType.STATE_TIMEOUT, payload=self.orch.state))

                # 4. Watchdog restore for audio ducking
                if self.orch.ducker.is_ducked:
                    if self.orch.state == State.IDLE or (now - self.orch.ducker.ducked_at) > 25.0:
                        LOG.warning("WATCHDOG: Restoring ducked audio volume.")
                        self.orch.ducker.restore()
            except Exception as exc:
                LOG.error(f"WATCHDOG error: {exc}")
