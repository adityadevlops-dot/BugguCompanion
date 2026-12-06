"""DSP Worker: Porcupine primary wake gate + Silero VAD v5 + utterance segmenter.

Phase 1 hard rule
-----------------
In IDLE and SLEEPING only a local wake event (Porcupine keyword or the hotkey
fallback) may open a capture.  VAD-only speech in those states is discarded
before it can reach any STT provider.  The gate lives in :class:`Segmenter`
and is covered by ``tests/test_wake_gate.py``.
"""

import collections
import math
import threading
import time
from typing import Callable, Optional

import numpy as np
import onnxruntime as ort

from .audio_in import AudioInputStream
from .config import (
    ENABLE_WAKE_GATE,
    END_SILENCE_MS,
    FRAME_MS,
    FRAME_SAMPLES,
    MIN_SPEECH_MS,
    PICOVOICE_ACCESS_KEY,
    PORCUPINE_PPN_PATH,
    SAMPLE_RATE,
    SILERO_THRESHOLD,
    SILERO_VAD_PATH,
    WAKE_ARM_WINDOW_SEC,
    WAKE_DEGRADED_LOG_INTERVAL_SEC,
    WAKE_ENGINE,
    WAKE_PRE_ROLL_MS,
    WAKE_SENSITIVITY_AWAKE,
    WAKE_SENSITIVITY_SLEEPING,
    WAKE_WHISPER_MODEL,
    WAKE_WHISPER_SILENCE_END_SEC,
)
from .drop_reasons import DropReason
from .events import Event, EventType, LOG
from .metrics import record_local_block, record_wake
from .wake.porcupine_gate import PorcupineGate
from .wake.whisper_gate import WhisperWakeGate

MAX_UTTERANCE_FRAMES = 312  # 10 s at 32 ms/frame


def _build_wake_gate():
    """Pick the best *local* wake engine that can actually start.

    Order (``BUGGU_WAKE_ENGINE`` selects one explicitly):

    ``passthrough``
        Anything with the PorcupineGate surface: ``available``, ``set_mode``,
        ``process(frame) -> bool``, ``close``.
    """
    if WAKE_ENGINE == "porcupine":
        return PorcupineGate(
            access_key=PICOVOICE_ACCESS_KEY,
            ppn_path=PORCUPINE_PPN_PATH,
            sensitivity_awake=WAKE_SENSITIVITY_AWAKE,
            sensitivity_sleeping=WAKE_SENSITIVITY_SLEEPING,
        )
    if WAKE_ENGINE == "whisper":
        return WhisperWakeGate(
            model_name=WAKE_WHISPER_MODEL,
            vad=SileroVADv5(str(SILERO_VAD_PATH)),
            silence_end_sec=WAKE_WHISPER_SILENCE_END_SEC,
            sensitivity_awake=WAKE_SENSITIVITY_AWAKE,
            sensitivity_sleeping=WAKE_SENSITIVITY_SLEEPING,
        )

    # auto: prefer Porcupine when it is genuinely configured, otherwise Whisper.
    if PICOVOICE_ACCESS_KEY and PORCUPINE_PPN_PATH.exists():
        gate = PorcupineGate(
            access_key=PICOVOICE_ACCESS_KEY,
            ppn_path=PORCUPINE_PPN_PATH,
            sensitivity_awake=WAKE_SENSITIVITY_AWAKE,
            sensitivity_sleeping=WAKE_SENSITIVITY_SLEEPING,
        )
        if gate.available:
            return gate
    return WhisperWakeGate(
        model_name=WAKE_WHISPER_MODEL,
        vad=SileroVADv5(str(SILERO_VAD_PATH)),
        silence_end_sec=WAKE_WHISPER_SILENCE_END_SEC,
        sensitivity_awake=WAKE_SENSITIVITY_AWAKE,
        sensitivity_sleeping=WAKE_SENSITIVITY_SLEEPING,
    )


class SileroVADv5:
    """ONNX Runtime wrapper for Silero VAD v5 on 512-sample (32 ms) 16 kHz frames."""

    def __init__(self, model_path: str) -> None:
        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        self._sess = ort.InferenceSession(model_path, sess_options=opts, providers=["CPUExecutionProvider"])
        self.reset()

    def reset(self) -> None:
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, 64), dtype=np.float32)
        self._sr = np.array(SAMPLE_RATE, dtype=np.int64)

    def prob(self, frame_512: np.ndarray) -> float:
        x = frame_512.reshape(1, FRAME_SAMPLES).astype(np.float32)
        inp = np.concatenate([self._context, x], axis=1)
        out, new_state = self._sess.run(
            None,
            {"input": inp, "state": self._state, "sr": self._sr},
        )
        self._state = new_state
        self._context = x[:, -64:]
        return float(out[0][0])


class Segmenter:
    """Deterministic frame-to-event state machine (no threads, easy to test).

    ``process(frame)`` returns a list of :class:`Event` objects.  The wake gate
    is evaluated before the VAD/privacy gate so a keyword can open a capture
    from the 1.5 s local pre-roll.
    """

    def __init__(
        self,
        vad,
        wake_gate: Optional[PorcupineGate] = None,
        pre_roll_frames: Optional[int] = None,
        end_silence_frames: Optional[int] = None,
        min_speech_frames: Optional[int] = None,
        wake_arm_sec: float = WAKE_ARM_WINDOW_SEC,
        in_idle: bool = True,
        in_sleeping: bool = False,
    ) -> None:
        self.vad = vad
        self.wake_gate = wake_gate
        self.wake_arm_sec = float(wake_arm_sec)
        self.pre_roll_frames = pre_roll_frames or max(1, math.ceil(WAKE_PRE_ROLL_MS / FRAME_MS))
        self.end_silence_frames = end_silence_frames or max(1, math.ceil(END_SILENCE_MS / FRAME_MS))
        self.min_speech_frames = min_speech_frames or max(1, math.ceil(MIN_SPEECH_MS / FRAME_MS))

        self.pre_roll: collections.deque[np.ndarray] = collections.deque(maxlen=self.pre_roll_frames)
        self.utt_frames: list[np.ndarray] = []
        self.in_speech = False
        self.speech_frames = 0
        self.silence_frames = 0
        self._wake_utt = False

        self._in_idle = bool(in_idle)
        self._in_sleeping = bool(in_sleeping)
        self._speaking_mode = False
        self._mic_gate_open = True
        self._wake_armed_until = 0.0
        self._wake_credit = False
        self._mode = "awake"
        self._last_degraded_log = 0.0
        self.last_drop_reason: Optional[DropReason] = None
        self._blocked_frames = 0
        self._blocked_reason: Optional[DropReason] = None

    # ------------------------------------------------------------------ gate
    def set_gate(
        self,
        open_gate: bool,
        speaking_mode: bool = False,
        in_idle: bool = True,
        in_sleeping: bool = False,
    ) -> None:
        self._mic_gate_open = bool(open_gate)
        self._speaking_mode = bool(speaking_mode)
        self._in_idle = bool(in_idle)
        self._in_sleeping = bool(in_sleeping)

    def set_mode(self, mode: str) -> None:
        self._mode = "sleeping" if str(mode).lower() == "sleeping" else "awake"
        self._in_sleeping = self._mode == "sleeping"
        if self.wake_gate is not None:
            self.wake_gate.set_mode(self._mode)

    def arm_wake(self, source: str = "hotkey") -> None:
        """Open a capture window without a Porcupine event (hotkey fallback)."""
        self._wake_armed_until = time.monotonic() + self.wake_arm_sec
        self._wake_credit = True
        record_wake(source)
        LOG.info(f"Wake gate: capture armed by {source} for {self.wake_arm_sec:.1f}s.")

    def _is_armed(self, now: float) -> bool:
        if self._wake_credit and now > self._wake_armed_until:
            self._wake_credit = False
        return self._wake_credit or now <= self._wake_armed_until

    # --------------------------------------------------------------- segment
    def _note_block(self, reason: DropReason, frames: int = 1) -> None:
        """Accumulate locally-blocked audio and flush it as seconds every ~0.8 s."""
        self.last_drop_reason = reason
        self._blocked_reason = reason
        self._blocked_frames += frames
        if self._blocked_frames >= 25:
            self._flush_blocked()

    def _flush_blocked(self) -> None:
        if self._blocked_frames and self._blocked_reason is not None:
            record_local_block(self._blocked_reason, self._blocked_frames * FRAME_MS / 1000.0)
        self._blocked_frames = 0
        self._blocked_reason = None

    def process(self, frame: np.ndarray) -> list[Event]:
        events: list[Event] = []
        now = time.monotonic()
        self.pre_roll.append(frame)

        # 1) Local wake engine runs in every state except muted/speaking gate.
        if self.wake_gate is not None:
            if not self.wake_gate.available:
                if now - self._last_degraded_log >= WAKE_DEGRADED_LOG_INTERVAL_SEC:
                    self._last_degraded_log = now
                    LOG.warning(
                        "WAKE DEGRADED: %s; hotkey-only, cloud wake disabled.",
                        self.wake_gate.error or "unknown",
                    )
            else:
                try:
                    detected = self.wake_gate.process(frame)
                except Exception as exc:  # noqa: BLE001 - never kill DSP
                    LOG.error(f"Wake gate process error: {exc}")
                    detected = False
                if detected:
                    source = getattr(self.wake_gate, "engine_name", "wake")
                    if self._speaking_mode:
                        self._reset_capture()
                        return [Event(EventType.BARGE_IN)]
                    self._wake_armed_until = now + self.wake_arm_sec
                    self._wake_credit = True
                    self._start_capture(from_wake=True)
                    record_wake(source)
                    # ``ts`` lets the orchestrator measure wake -> acknowledgement
                    # latency across the event queue, without guessing where the
                    # wake happened.
                    return [
                        Event(
                            EventType.WAKE_DETECTED,
                            payload={"source": source, "ts": now},
                        )
                    ]

        # 2) Mic/speaking gate.
        if self._speaking_mode or not self._mic_gate_open:
            self._note_block(DropReason.SPEAKING if self._speaking_mode else DropReason.MIC_GATED)
            self._reset_capture()
            return events

        # 3) Privacy hard rule: no VAD-only capture in IDLE/SLEEPING.
        if (self._in_idle or self._in_sleeping) and not self._is_armed(now):
            self._note_block(
                DropReason.SLEEPING_NO_WAKE if self._in_sleeping else DropReason.IDLE_NO_WAKE
            )
            self._reset_capture()
            return events

        # 4) VAD.
        try:
            prob = self.vad.prob(frame)
        except Exception as exc:  # noqa: BLE001 - reset and continue
            LOG.error(f"Silero VAD error: {exc}")
            self._note_block(DropReason.VAD_ERROR)
            try:
                self.vad.reset()
            except Exception:
                pass
            self._reset_capture()
            return events

        rms = float(np.sqrt(np.mean(np.square(frame))))
        is_speech = prob >= SILERO_THRESHOLD and rms >= 0.010

        if is_speech:
            if not self.in_speech:
                self.in_speech = True
                self.speech_frames = 0
                self.silence_frames = 0
                self.utt_frames.extend(self.pre_roll)
                self._wake_utt = self._wake_credit
                self._wake_credit = False
                events.append(Event(EventType.SPEECH_START))
            self.speech_frames += 1
            self.silence_frames = 0
            self.utt_frames.append(frame)
            if len(self.utt_frames) >= MAX_UTTERANCE_FRAMES:
                events.extend(self._flush())
        elif self.in_speech:
            self.utt_frames.append(frame)
            self.silence_frames += 1
            if self.silence_frames >= self.end_silence_frames:
                events.extend(self._flush())

        return events

    def _start_capture(self, from_wake: bool) -> None:
        self._flush_blocked()
        self.in_speech = True
        self.speech_frames = self.min_speech_frames
        self.silence_frames = 0
        self.utt_frames = list(self.pre_roll)
        self._wake_utt = from_wake

    def _flush(self) -> list[Event]:
        events: list[Event] = []
        if not self.utt_frames:
            self._note_block(DropReason.EMPTY)
            self._reset_capture()
            return events
        if self.speech_frames < self.min_speech_frames:
            self._note_block(DropReason.TOO_SHORT)
            LOG.info(
                "DSP drop: reason=%s speech_frames=%d min=%d",
                DropReason.TOO_SHORT.value,
                self.speech_frames,
                self.min_speech_frames,
            )
            self._reset_capture()
            return events

        # Defence in depth: never emit an IDLE/SLEEPING utterance without a wake.
        if (self._in_idle or self._in_sleeping) and not self._wake_utt:
            reason = (
                DropReason.SLEEPING_NO_WAKE if self._in_sleeping else DropReason.IDLE_NO_WAKE
            )
            self._note_block(reason, frames=len(self.utt_frames))
            self._flush_blocked()
            LOG.error(
                "PRIVACY: blocked idle/sleeping utterance upload (reason=%s, seconds=%.2f).",
                reason.value,
                len(self.utt_frames) * FRAME_MS / 1000.0,
            )
            self._reset_capture()
            return events

        audio = np.concatenate(self.utt_frames, axis=0)
        events.append(
            Event(
                EventType.UTTERANCE_READY,
                payload={
                    "audio": audio,
                    "from_wake": self._wake_utt,
                    "source": "wake" if self._wake_utt else "followup",
                },
            )
        )
        self._reset_capture()
        return events

    def _reset_capture(self) -> None:
        self.in_speech = False
        self.speech_frames = 0
        self.silence_frames = 0
        self.utt_frames = []
        self._wake_utt = False

    def reset(self) -> None:
        self._flush_blocked()
        self.pre_roll.clear()
        self._reset_capture()
        self._wake_credit = False
        self._wake_armed_until = 0.0
        try:
            self.vad.reset()
        except Exception:
            pass


class DSPWorker:
    """Processes audio frames in a dedicated thread with Porcupine primary wake gate."""

    def __init__(
        self,
        audio_in: AudioInputStream,
        emit_event: Callable[[Event], None],
        end_silence_ms: int = END_SILENCE_MS,
        vad=None,
        wake_gate: Optional[PorcupineGate] = None,
    ) -> None:
        self.audio_in = audio_in
        self.emit_event = emit_event
        self._vad = vad if vad is not None else SileroVADv5(str(SILERO_VAD_PATH))

        if wake_gate is None and ENABLE_WAKE_GATE:
            wake_gate = _build_wake_gate()
        self._wake_gate = wake_gate
        self.wake_engine = getattr(wake_gate, "engine_name", "none") if wake_gate is not None else "none"
        self.porcupine_active = bool(wake_gate is not None and wake_gate.available)
        self.degraded_mode = not self.porcupine_active
        self.degraded_reason = wake_gate.error if wake_gate is not None else "wake_gate_disabled"

        self._segmenter = Segmenter(
            vad=self._vad,
            wake_gate=self._wake_gate,
            end_silence_frames=max(1, math.ceil(end_silence_ms / FRAME_MS)),
            in_idle=True,
        )

        self._running = False
        self._thread: Optional[threading.Thread] = None
        self.last_processed_ts = time.monotonic()

    # ------------------------------------------------------------- lifecycle
    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self.last_processed_ts = time.monotonic()
        self._thread = threading.Thread(target=self._loop, name="BugguDSP", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._wake_gate is not None:
            self._wake_gate.close()
            self._wake_gate = None

    def restart(self) -> None:
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._segmenter.reset()
        self.start()

    # --------------------------------------------------------------- control
    def set_gate(
        self,
        open_gate: bool,
        speaking_mode: bool = False,
        in_idle: bool = True,
        in_sleeping: bool = False,
    ) -> None:
        self._segmenter.set_gate(open_gate, speaking_mode, in_idle, in_sleeping)

    def set_mode(self, mode: str) -> None:
        self._segmenter.set_mode(mode)

    def arm_wake(self, source: str = "hotkey") -> None:
        self._segmenter.arm_wake(source)

    @property
    def wake_gate(self):
        """The live gate object (``None`` when the gate is disabled).

        Exposed so startup reporting and offline tools can ask the engine what it
        actually is, instead of re-deriving it from config and getting it wrong.
        """
        return self._wake_gate

    # ------------------------------------------------------------------ loop
    def _loop(self) -> None:
        while self._running:
            frame = self.audio_in.pop_frame()
            if frame is None:
                time.sleep(0.008)
                continue
            self.last_processed_ts = time.monotonic()
            for event in self._segmenter.process(frame):
                self.emit_event(event)
