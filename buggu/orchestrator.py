"""Event-driven Orchestrator: single asyncio loop owning Buggu's state machine."""

import asyncio
import re
import threading
import time
from typing import Callable, Optional

import numpy as np

from .aec import OptionalAEC3
from .audio_in import AudioInputStream
from .config import (
    CLOUD_AUDIO_BUDGET_SEC_PER_HOUR,
    CLOUD_BUDGET_WINDOW_SEC,
    ENABLE_CLOUD_BUDGET_GUARD,
    ENABLE_COHERENCE_GATE,
    ENABLE_HOTKEY_WAKE,
    FOLLOWUP_ACTIVE_SEC,
    FOLLOWUP_MEDIA_TIMEOUT_SEC,
    FOLLOWUP_TIMEOUT_SEC,
    HOTKEY_ALWAYS,
    LISTENING_TIMEOUT_SEC,
    SAMPLE_RATE,
    SPEAKING_MAX_TIMEOUT_SEC,
    THINKING_TIMEOUT_SEC,
    USER_NAME,
    WAKE_HOTKEY,
    WAKE_WORDS,
)
from .drop_reasons import DropReason
from .dsp import DSPWorker
from .ducking import AudioDucker
from .events import Event, EventType, LOG, State, log_transition, log_turn
from .llm import _ROUTER, run_llm_streaming
from .loopback import LoopbackReference
from . import ext_bridge, memory, metrics, smtc
from .speaker_verify import OptionalSpeakerVerifier
from .stt import _STT_ROUTER, transcribe_segment_with_meta
from .tts_out import PCMAudioPlayer

from rapidfuzz import fuzz

_STOP_FOLLOWUP_WORDS = {"bas", "thanks", "thank you", "ruko", "ok bye", "bye", "stop listening"}
_SLEEP_PHRASES = {
    "sleep mode", "sleep mode on", "go to sleep", "so ja", "so jao", "sleep", "buggu sleep",
}
_CONVERSATION_ON_PHRASES = {
    "let's talk", "lets talk", "stay awake", "conversation mode",
    "conversation mode on", "baat karte hain", "talk to me",
    "lambi baat", "baat karo", "baat kar", "mujhse baat kar", "chalo baat karte hain",
}
_WAKE_REGEX = re.compile(
    r"(?:\b(?:bugg+u+|bhagg+u+|bagg+u+)\b|बुग्गू|बुगगू|बग्गू|बगगू|भग्गू|बगू|बुगू|बगु|बुगु)",
    re.IGNORECASE,
)

_DEV_TO_LATIN = str.maketrans({
    "ब": "b", "भ": "b", "ग": "g", "घ": "g",
    "ु": "u", "ू": "u", "उ": "u", "ऊ": "u",
    "अ": "a", "आ": "a", "ा": "a",
    "्": "", "ं": "", "ँ": "", "़": "",
})


def is_wake_phrase(text: str) -> bool:
    """Tight wake-word matcher for Roman and Devanagari 'Buggu'."""
    low = text.lower().strip()
    if _WAKE_REGEX.search(low):
        return True
    norm = re.sub(r"[^a-z\s]", "", low.translate(_DEV_TO_LATIN))
    for word in norm.split()[:4]:
        if len(word) >= 5 and fuzz.ratio(word, "buggu") >= 82:
            return True
    return False


def _warm_embedder() -> None:
    """Pay the one-time fastembed/ONNX model load at startup, not mid-turn.

    ``memory.retrieve_top_k_facts`` embeds the user's utterance for every LLM
    step.  The very first embed loads a 34 MB ONNX model and was measured at
    1.84 s, which landed directly between STT and the LLM.  Best-effort: a
    failure must never stop Buggu from starting.
    """
    try:
        memory.retrieve_top_k_facts("warm up", k=1)
    except Exception as exc:  # noqa: BLE001 - warm-up is optional
        LOG.warning(f"Memory embedder warm-up failed: {type(exc).__name__}: {exc}")


def cloud_upload_allowed(state: State, from_wake: bool) -> bool:
    """Phase 1 invariant: IDLE/SLEEPING audio may never be uploaded without a wake.

    Kept as a module-level function so tests can assert the invariant directly
    and so the orchestrator can raise in debug builds if a caller violates it.
    """
    return not (state in (State.IDLE, State.SLEEPING) and not from_wake)


class Orchestrator:
    """Owns the single asyncio loop, state machine, turn cancellation, and timeouts."""

    def __init__(self, on_state_change: Callable[[State, str], None]) -> None:
        self.on_state_change = on_state_change
        self.state = State.IDLE
        self.state_entered_at = time.monotonic()
        self.turn_id = 0
        self.voice_enabled = True

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._event_q: Optional[asyncio.Queue[Event]] = None
        self._turn_task: Optional[asyncio.Task] = None
        self._timeout_task: Optional[asyncio.Task] = None
        self._cancel_flag = False
        self._in_followup = False
        self._continuous_mode = False
        self._sleeping = False
        self._sleep_entered_at = 0.0
        self._started_at = time.monotonic()
        self._study_utterance_handler: Optional[Callable[[str], Optional[str]]] = None

        # Phase 1: wake fallback + cloud budget state
        self._hotkey = None
        self._wake_warning_spoken = False
        self._quiet_mode = False
        self._budget_warning_pending = False
        self._reenroll_pending = False
        self._pending_wake_ts: Optional[float] = None
        self._pending_wake_source = "wake"

        self.audio_in = AudioInputStream()
        self.tts = PCMAudioPlayer()
        self.dsp = DSPWorker(self.audio_in, self.post_event)
        self.ducker = AudioDucker()
        self.loopback = LoopbackReference()
        self.aec = OptionalAEC3()
        self.speaker_verify = OptionalSpeakerVerifier()

        from .tools import register_reenroll_callback, register_sleep_callback
        register_sleep_callback(self.enter_sleep_mode)
        register_reenroll_callback(self.request_reenroll)

    def request_reenroll(self) -> str:
        """Arm the next utterance to replace the stored voiceprint.

        Phase 2: auto-enrollment on the first wake makes whoever speaks first
        "the user".  This lets the real owner correct that by asking.
        """
        if not self.speaker_verify.enabled:
            return "Voice verification is off, so there is nothing to enroll."
        self._reenroll_pending = True
        log_turn(self.turn_id, "ORCH", "Voiceprint re-enrollment armed for the next utterance")
        return (
            "Theek hai. Ab bolo — main tumhari awaaz yaad kar lungi. "
            "Say a full sentence or two so I can learn your voice."
        )

    def enter_sleep_mode(self) -> None:
        self._sleeping = True
        self._continuous_mode = False
        self._sleep_entered_at = time.monotonic()
        self.dsp.set_mode("sleeping")
        self.dsp.set_gate(open_gate=True, speaking_mode=False, in_idle=True, in_sleeping=True)

    def set_study_utterance_handler(self, handler: Callable[[str], Optional[str]]) -> None:
        self._study_utterance_handler = handler

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        ready = threading.Event()
        self._thread = threading.Thread(
            target=self._run_loop, args=(ready,), name="BugguOrchestrator", daemon=True
        )
        self._thread.start()
        ready.wait(timeout=3.0)
        ext_bridge.start_bridge()
        metrics.METRICS.start_exporter()

        # Phase 1 fallback ladder: warning colour + one spoken notice, then a
        # global hotkey.  Never fall back to cloud-STT wake detection.
        if self.dsp.degraded_mode:
            self.post_event(Event(EventType.WAKE_DEGRADED, payload={"reason": self.dsp.degraded_reason}))
        if ENABLE_HOTKEY_WAKE and (self.dsp.degraded_mode or HOTKEY_ALWAYS):
            self._start_hotkey()

    def _start_hotkey(self) -> None:
        try:
            from .wake.hotkey import HotkeyWake

            self._hotkey = HotkeyWake(WAKE_HOTKEY, self._on_hotkey)
            if self._hotkey.start():
                LOG.info(f"Hotkey wake active: {WAKE_HOTKEY}")
            else:
                LOG.warning(f"Hotkey wake unavailable: {self._hotkey.error}")
        except Exception as exc:  # noqa: BLE001 - optional fallback
            LOG.warning(f"Hotkey wake could not start: {exc}")

    def _on_hotkey(self) -> None:
        # Runs on the hotkey thread; post to the asyncio loop.
        self.post_event(Event(EventType.WAKE_HOTKEY, payload={"source": "hotkey"}))

    def post_event_wake_hotkey(self) -> None:
        """Public, thread-safe local wake trigger used by the UI orb click."""
        self.post_event(Event(EventType.WAKE_HOTKEY, payload={"source": "tap"}))

    def stop(self) -> None:
        if self._hotkey is not None:
            self._hotkey.stop()
            self._hotkey = None
        ext_bridge.stop_bridge()
        metrics.METRICS.log_snapshot()
        metrics.METRICS.write_snapshot()
        metrics.METRICS.stop_exporter()
        self.post_event(Event(EventType.SHUTDOWN))
        try:
            memory.run_session_learning_batch()
            memory.apply_retention_policy(days=30)
        except Exception:
            pass
        self.ducker.restore()
        self.loopback.stop()
        self.dsp.stop()
        self.audio_in.close()
        self.tts.close()
        try:
            _STT_ROUTER.close()
        except Exception:  # noqa: BLE001 - shutdown must never raise
            pass

    def post_event(self, event: Event) -> None:
        if self._loop and self._event_q and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._event_q.put_nowait, event)

    def post_proactive(self, text: str, alert: bool = False) -> None:
        self.post_event(Event(EventType.PROACTIVE_SPEAK, payload={"text": text, "alert": alert}))

    def _run_loop(self, ready: threading.Event) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._event_q = asyncio.Queue()
        ready.set()
        self._loop.run_until_complete(self._main())

    async def _main(self) -> None:
        self.audio_in.open()
        self.tts.open()
        self.loopback.start()
        self.dsp.start()
        _ROUTER.start_keepalive_ping()
        await asyncio.to_thread(_STT_ROUTER.warm_connections)
        # Keep the Deepgram socket alive: a cold handshake measured 340-460 ms
        # TCP + 380-490 ms TLS, and a dead pooled socket used to cost a 6 s
        # stalled write before the retry.  This thread removes both.
        _STT_ROUTER.start_keepalive_ping(interval_sec=30.0)
        await self.tts.warm_wake_pcm()
        # Measured: the first fastembed/ONNX load costs ~1.8 s and used to be
        # paid inside the first turn, inside llm._build_messages.  Do it now, on
        # a worker thread, so the first reply is as fast as every later one.
        await asyncio.to_thread(_warm_embedder)
        self._transition(State.IDLE, "startup")

        while True:
            ev = await self._event_q.get()
            if ev.type == EventType.SHUTDOWN:
                if self._timeout_task and not self._timeout_task.done():
                    self._timeout_task.cancel()
                await self._cancel_turn()
                break
            await self._handle_event(ev)

    def _transition(self, new_state: State, reason: str = "", status_text: str = "") -> None:
        old = self.state
        self.state = new_state
        self.state_entered_at = time.monotonic()
        log_transition(self.turn_id, old, new_state, reason)

        # Update DSP mic gate & speaking mode
        if new_state == State.SPEAKING:
            self.dsp.set_gate(open_gate=False, speaking_mode=True, in_idle=False)
        elif new_state == State.THINKING:
            self.dsp.set_gate(open_gate=False, speaking_mode=False, in_idle=False)
        else:
            self.dsp.set_gate(open_gate=True, speaking_mode=False, in_idle=(new_state in (State.IDLE, State.SLEEPING)))

        # Cancel old state timeout and arm new one if non-IDLE
        if self._timeout_task and not self._timeout_task.done():
            self._timeout_task.cancel()
            self._timeout_task = None

        followup_sec = FOLLOWUP_MEDIA_TIMEOUT_SEC if (new_state == State.FOLLOWUP and smtc.is_media_playing()) else FOLLOWUP_TIMEOUT_SEC
        timeout_map = {
            State.LISTENING: LISTENING_TIMEOUT_SEC,
            State.THINKING: THINKING_TIMEOUT_SEC,
            State.SPEAKING: SPEAKING_MAX_TIMEOUT_SEC,
            State.FOLLOWUP: followup_sec,
            State.ALERT: 10.0,
        }
        if new_state in timeout_map:
            self._timeout_task = asyncio.create_task(
                self._state_timer(new_state, timeout_map[new_state], self.turn_id)
            )

        self.on_state_change(new_state, status_text)

    async def _state_timer(self, expected_state: State, delay: float, tid: int) -> None:
        try:
            await asyncio.sleep(delay)
            if self.state == expected_state:
                self.post_event(Event(EventType.STATE_TIMEOUT, payload=expected_state, turn_id=tid))
        except asyncio.CancelledError:
            pass

    async def _cancel_turn(self) -> None:
        self._cancel_flag = True
        self.tts.flush()
        if self._turn_task and not self._turn_task.done():
            self._turn_task.cancel()
            try:
                await self._turn_task
            except asyncio.CancelledError:
                pass
        self._turn_task = None
        self._cancel_flag = False

    async def _handle_event(self, ev: Event) -> None:
        if self._sleeping and self.state == State.SLEEPING:
            if ev.type in (EventType.WAKE_HOTKEY, EventType.WAKE_DETECTED):
                # Phase 1: the ONLY way out of SLEEPING is a local wake (hotkey
                # or the offline keyword engine).  No mic audio is uploaded.
                await self._cancel_turn()
                self.turn_id += 1
                self._turn_task = asyncio.create_task(self._run_wake_from_sleep(self.turn_id))
            elif ev.type == EventType.UTTERANCE_READY:
                # Phase 1: SLEEPING audio is dropped locally, never transcribed.
                payload = ev.payload
                audio = payload["audio"] if isinstance(payload, dict) else payload
                seconds = len(audio) / float(SAMPLE_RATE)
                metrics.record_precloud_block(DropReason.SLEEPING_NO_WAKE, seconds)
                metrics.record_wake_rejected(DropReason.SLEEPING_NO_WAKE)
                log_turn(
                    self.turn_id,
                    "GATE",
                    f"Dropped SLEEPING audio locally ({seconds:.2f}s, no cloud STT)",
                )
            elif ev.type == EventType.TURN_DONE:
                if self._sleeping:
                    self._transition(State.SLEEPING, "sleep_hold", "Sleeping...")
                else:
                    self._transition(State.IDLE, "woke_up", "")
            return

        if ev.type == EventType.WAKE_DETECTED:
            await self._cancel_turn()
            self.turn_id += 1
            tid = self.turn_id
            payload = ev.payload or {}
            source = payload.get("source", "wake") if isinstance(payload, dict) else "wake"
            wake_ts = payload.get("ts") if isinstance(payload, dict) else None
            # Time from the frame that produced the wake to the moment the
            # acknowledgement is audible.  Recorded in _run_wake_ack, because
            # everything before the first TTS sample is what the user feels.
            self._pending_wake_ts = float(wake_ts) if isinstance(wake_ts, (int, float)) else time.monotonic()
            self._pending_wake_source = source
            # A local keyword wakes Buggu without a key press; the reply must not
            # depend on the user pressing a hotkey afterwards.  Re-arm the capture
            # window here as well, because the engine's own arm may have expired
            # while Whisper was still decoding the window.
            self.dsp.arm_wake(source)
            log_turn(tid, "ORCH", f"Local wake detected by {source}; capture armed")
            self._turn_task = asyncio.create_task(self._run_wake_ack(tid))

        elif ev.type == EventType.WAKE_HOTKEY:
            # Same path as a keyword event: arm the local capture window and
            # acknowledge.  This never uploads audio by itself.
            await self._cancel_turn()
            self.turn_id += 1
            tid = self.turn_id
            self.dsp.arm_wake("hotkey")
            log_turn(tid, "ORCH", "Hotkey wake pressed; capture armed")
            self._turn_task = asyncio.create_task(self._run_wake_ack(tid))

        elif ev.type == EventType.SPEECH_START:
            if self.state in (State.IDLE, State.FOLLOWUP):
                self._in_followup = self.state == State.FOLLOWUP
                self._transition(State.LISTENING, "speech_start", "Sun rahi hoon...")

        elif ev.type == EventType.BARGE_IN:
            if self.state == State.SPEAKING:
                log_turn(self.turn_id, "ORCH", "Barge-in! Flushing TTS and cancelling turn")
                await self._cancel_turn()
                self._in_followup = True
                self._transition(State.LISTENING, "barge_in", "Sun rahi hoon...")

        elif ev.type == EventType.UTTERANCE_READY:
            if self.state in (State.IDLE, State.LISTENING, State.FOLLOWUP):
                payload = ev.payload
                if isinstance(payload, dict):
                    audio = payload["audio"]
                    from_wake = bool(payload.get("from_wake", False))
                else:
                    audio = payload
                    from_wake = False
                was_followup = self._in_followup or (self.state == State.FOLLOWUP)
                self._in_followup = False
                await self._cancel_turn()
                self.turn_id += 1
                tid = self.turn_id
                self._turn_task = asyncio.create_task(
                    self._run_utterance_turn(tid, audio, require_wake=not (was_followup or from_wake), from_wake=from_wake or was_followup)
                )

        elif ev.type == EventType.PROACTIVE_SPEAK:
            if self.state in (State.IDLE, State.FOLLOWUP):
                self.turn_id += 1
                tid = self.turn_id
                data = ev.payload or {}
                self._turn_task = asyncio.create_task(
                    self._run_proactive_turn(tid, data.get("text", ""), bool(data.get("alert", False)))
                )

        elif ev.type == EventType.TURN_DONE:
            tid = ev.turn_id
            enter_followup = bool(ev.payload)
            if self._sleeping:
                self._transition(State.SLEEPING, f"turn_{tid}_sleep", "Sleeping...")
            elif self.state != State.IDLE:
                if enter_followup:
                    self._transition(State.FOLLOWUP, f"turn_{tid}_done", "Bolo...")
                else:
                    self._transition(State.IDLE, f"turn_{tid}_done", "")

        elif ev.type == EventType.STATE_TIMEOUT:
            if self.state == State.FOLLOWUP and self._continuous_mode:
                # In continuous conversation mode, keep FOLLOWUP alive until user stops
                self._transition(State.FOLLOWUP, "continuous_keepalive", "Listening...")
                return
            LOG.warning(f"turn={self.turn_id:04d} | TIMEOUT | State {self.state.value} timed out")
            self._in_followup = False
            await self._cancel_turn()
            self._transition(State.IDLE, "timeout", "")

    async def _run_wake_from_sleep(self, tid: int) -> None:
        """Leave SLEEPING because of a local wake event (hotkey or keyword).

        Phase 1: this replaced ``_run_sleep_wake_check``, which transcribed
        SLEEPING audio in the cloud.  No audio is read here at all.
        """
        metrics.record_wake(self.dsp.wake_engine if not self.dsp.degraded_mode else "hotkey")
        self._sleeping = False
        self.dsp.set_mode("awake")
        self.dsp.set_gate(open_gate=True, speaking_mode=False, in_idle=True, in_sleeping=False)
        log_turn(tid, "ORCH", "Waking up from Sleep Mode (local wake only, 0 bytes uploaded)")
        try:
            self._transition(State.SPEAKING, "wake_from_sleep", "Uth gayi!")
            if self.voice_enabled:
                await self.tts.synthesize_and_enqueue("Main uth gayi hoon! Bolo kya kaam hai?")
                await self.tts.wait_until_drained(timeout=8.0)
        except asyncio.CancelledError:
            raise
        finally:
            self.post_event(Event(EventType.TURN_DONE, payload=True, turn_id=tid))

    async def _run_wake_ack(self, tid: int) -> None:
        enter_followup = True
        try:
            self.ducker.duck()
            self._transition(State.SPEAKING, "wake_ack", "Haan bolo!")
            if self.voice_enabled:
                # ``on_first_audio`` runs when the first acknowledgement sample is
                # queued, which is the honest end of "wake -> earcon".
                def _note_first_audio() -> None:
                    wake_ts = getattr(self, "_pending_wake_ts", None)
                    source = getattr(self, "_pending_wake_source", "wake")
                    if wake_ts is None:
                        return
                    latency_ms = (time.monotonic() - wake_ts) * 1000.0
                    metrics.record_wake_latency(source, latency_ms, fired=True)
                    log_turn(
                        tid,
                        "WAKE_LAT",
                        f"source={source} wake_to_earcon={latency_ms:.0f}ms",
                    )
                    self._pending_wake_ts = None

                await self.tts.play_wake_ack(on_first_audio=_note_first_audio)
                await self.tts.wait_until_drained(timeout=4.0)
        except asyncio.CancelledError:
            enter_followup = False
            raise
        finally:
            self.ducker.restore()
            self.post_event(Event(EventType.TURN_DONE, payload=enter_followup, turn_id=tid))

    async def _run_proactive_turn(self, tid: int, text: str, alert: bool) -> None:
        try:
            if not text:
                return
            self._transition(State.ALERT if alert else State.SPEAKING, "proactive", "Buggu...")
            if self.voice_enabled:
                await self.tts.synthesize_and_enqueue(text)
                await self.tts.wait_until_drained()
        except asyncio.CancelledError:
            raise
        finally:
            self.post_event(Event(EventType.TURN_DONE, payload=False, turn_id=tid))

    async def _run_utterance_turn(self, tid: int, audio: np.ndarray, require_wake: bool, from_wake: bool = False) -> None:
        enter_followup = False
        try:
            # Phase 3: Real AEC3 + auto delay calibration, then second-stage coherence gate
            ref_audio = self.loopback.get_recent(len(audio) + SAMPLE_RATE)
            est_delay = self.loopback.estimate_delay_ms(audio, ref_audio)
            self.aec.maybe_recalibrate(self.loopback.current_device_name, est_delay)
            audio = self.aec.process(audio, ref_audio)

            media_playing = await asyncio.to_thread(smtc.is_media_playing)
            if ENABLE_COHERENCE_GATE:
                is_bleed, score = self.loopback.is_playback_bleed(audio)
                if is_bleed or (not require_wake and media_playing and score >= 0.45):
                    log_turn(
                        tid,
                        "GATE",
                        f"Rejected playback bleed (reason={DropReason.COHERENCE_BLEED.value}, "
                        f"coherence={score:.2f}, media={media_playing})",
                    )
                    metrics.record_precloud_block(DropReason.COHERENCE_BLEED, len(audio) / SAMPLE_RATE)
                    enter_followup = not require_wake
                    return

            if self._reenroll_pending:
                self._reenroll_pending = False
                ok = self.speaker_verify.enroll(audio, replace=True)
                reason = self.speaker_verify.last_reason
                log_turn(
                    tid,
                    "SPEAKER",
                    f"re-enroll {'succeeded' if ok else 'FAILED'} "
                    f"({len(audio) / float(SAMPLE_RATE):.2f}s, reason={reason})",
                )
                self._transition(State.SPEAKING, "reenroll", "Awaaz yaad ho gayi")
                if self.voice_enabled:
                    spoken = (
                        "Done! Ab main sirf tumhari awaaz pe dhyan dungi."
                        if ok
                        else "Awaaz theek se sunai nahi di — thoda zor se, do line bolo."
                    )
                    await self.tts.synthesize_and_enqueue(spoken)
                    await self.tts.wait_until_drained(timeout=8.0)
                return

            accepted = self.speaker_verify.is_enrolled_user(audio)
            reason = self.speaker_verify.last_reason
            score = self.speaker_verify.last_score
            if not accepted:
                log_turn(
                    tid,
                    "SPEAKER",
                    f"REJECTED (reason={reason}, "
                    f"score={score:.2f}, threshold={self.speaker_verify.threshold:.2f})"
                    if score is not None
                    else f"REJECTED (reason={reason}, no score)",
                )
                metrics.record_precloud_block(DropReason.SPEAKER_REJECTED, len(audio) / SAMPLE_RATE)
                return
            # Accept is logged too: a silent accept made the previous live run
            # impossible to explain, and hid the fact that a stranger's clip
            # had been let through.
            log_turn(
                tid,
                "SPEAKER",
                f"accepted (reason={reason}, "
                f"score={'n/a' if score is None else f'{score:.2f}'}, "
                f"threshold={self.speaker_verify.threshold:.2f})",
            )

            # Cloud budget guard (Phase 1 flag): over budget -> wake word only, no followups.
            if ENABLE_CLOUD_BUDGET_GUARD and not from_wake:
                used = metrics.METRICS.window_total("cloud_audio_seconds", CLOUD_BUDGET_WINDOW_SEC)
                if used >= CLOUD_AUDIO_BUDGET_SEC_PER_HOUR:
                    self._quiet_mode = True
                    log_turn(
                        tid,
                        "BUDGET",
                        f"Blocked upload (reason={DropReason.CLOUD_BUDGET.value}, used={used:.0f}s/1h)",
                    )
                    metrics.record_precloud_block(DropReason.CLOUD_BUDGET, len(audio) / SAMPLE_RATE)
                    if not self._budget_warning_pending:
                        self._budget_warning_pending = True
                        self.post_proactive(
                            "Cloud audio budget khatam ho gaya. Ab main sirf wake word par sunungi."
                        )
                    return

            # Phase 1 hard invariant, enforced on the live path (previously only
            # asserted in tests): IDLE/SLEEPING audio is never uploaded unless a
            # local wake opened the capture window.
            if not cloud_upload_allowed(self.state, from_wake):
                seconds = len(audio) / float(SAMPLE_RATE)
                metrics.record_precloud_block(DropReason.IDLE_NO_WAKE, seconds)
                log_turn(
                    tid,
                    "GATE",
                    f"Blocked upload (reason={DropReason.IDLE_NO_WAKE.value}, "
                    f"state={self.state.value}, {seconds:.2f}s) — no local wake",
                )
                return

            self.ducker.duck()
            self._transition(State.THINKING, "stt_start", "Samajh rahi hoon...")
            cause = (
                metrics.UploadCause.WAKE_TRIGGERED
                if from_wake
                else (metrics.UploadCause.FOLLOWUP if not require_wake else metrics.UploadCause.IDLE_VAD)
            )
            log_turn(
                tid,
                "CLOUD_AUDIO",
                f"cause={cause.value} seg_sec={len(audio) / float(SAMPLE_RATE):.2f}",
            )
            text, stt_reason = await asyncio.to_thread(transcribe_segment_with_meta, audio, tid, cause)
            # Cloud-without-wake audit: this is the only place audio leaves the
            # machine, so the counter lives here rather than in the DSP.  A wake
            # match is either a wake-opened capture or a FOLLOWUP turn (the user
            # is already mid-conversation); anything else is a policy violation.
            if cause in (metrics.UploadCause.IDLE_VAD, metrics.UploadCause.SLEEP_VAD):
                metrics.record_cloud_without_wake(cause.value, len(audio) / float(SAMPLE_RATE))
            if not text:
                if stt_reason is not None:
                    log_turn(tid, "STT", f"No transcript (reason={stt_reason.value})")
                enter_followup = not require_wake
                return

            low = text.lower().strip()
            has_wake = is_wake_phrase(text) or any(
                re.search(rf"\b{re.escape(w)}\b", low) for w in WAKE_WORDS
            )

            if require_wake and not has_wake:
                log_turn(
                    tid,
                    "ORCH",
                    f"Ignored non-wake speech (reason={DropReason.WAKE_REQUIRED_BUT_MISSING.value}): {text!r}",
                )
                metrics.record_wake_rejected(DropReason.WAKE_REQUIRED_BUT_MISSING)
                return

            if not require_wake and low in _STOP_FOLLOWUP_WORDS:
                self._continuous_mode = False
                log_turn(tid, "ORCH", "User ended FOLLOWUP / continuous mode")
                if self.voice_enabled:
                    self._transition(State.SPEAKING, "bye", "Okay!")
                    await self.tts.synthesize_and_enqueue("Got it!")
                    await self.tts.wait_until_drained(timeout=3.0)
                return

            cleaned = re.sub(
                r"^(?:hi|hey|hello|ok|okay|oye|sun|suno|हाय|हे|हेलो|ओये|सुनो)?\s*(?:bugg+u+|bhagg+u+|bagg+u+|बुग्गू|बुगगू|बग्गू|बगगू|भग्गू)[,!.\s।?]*",
                "",
                text,
                flags=re.IGNORECASE,
            ).strip()

            # Bare wake word ("Buggu" / "Hey Buggu")
            if not cleaned or len(cleaned) <= 2:
                self._transition(State.SPEAKING, "wake_ack", "Yes, tell me!")
                if self.voice_enabled:
                    await self.tts.play_wake_ack()
                    await self.tts.wait_until_drained(timeout=4.0)
                enter_followup = True
                return

            # Sleep mode fast-path ("sleep mode", "so ja", "go to sleep")
            cleaned_low = re.sub(r"[?!.,]+$", "", cleaned.lower().strip())
            if cleaned_low in _SLEEP_PHRASES:
                self.enter_sleep_mode()
                self._transition(State.SPEAKING, "sleep_on", "Sleeping...")
                if self.voice_enabled:
                    await self.tts.synthesize_and_enqueue("Theek hai, main so rahi hoon.")
                    await self.tts.wait_until_drained(timeout=8.0)
                self._sleep_entered_at = time.monotonic()
                enter_followup = False
                return

            # Continuous conversation mode trigger
            if cleaned_low in _CONVERSATION_ON_PHRASES:
                self._continuous_mode = True
                self._transition(State.SPEAKING, "continuous_on", "I'm all ears!")
                if self.voice_enabled:
                    await self.tts.synthesize_and_enqueue("Sure, I am all ears! Just say stop listening whenever you are done.")
                    await self.tts.wait_until_drained(timeout=8.0)
                enter_followup = True
                return

            # Deterministic Study Mode check-in & voice commands (no LLM on hot path)
            if self._study_utterance_handler is not None:
                study_reply = self._study_utterance_handler(cleaned)
                if study_reply is not None:
                    log_turn(tid, "STUDY", f"Deterministic reply: {study_reply}")
                    self._transition(State.SPEAKING, "study_cmd", "Study Mode")
                    if self.voice_enabled:
                        await self.tts.synthesize_and_enqueue(study_reply)
                        await self.tts.wait_until_drained(timeout=10.0)
                    enter_followup = "?" in study_reply
                    return

            # Play soft instant chime so user knows Buggu heard them immediately
            if self.voice_enabled:
                self.tts.play_earcon()

            # Stream LLM sentence-by-sentence into TTS (with 700ms filler if LLM is slow)
            self._transition(State.THINKING, "llm_start", "Soch rahi hoon...")
            sent_q: asyncio.Queue[Optional[str]] = asyncio.Queue()
            loop = asyncio.get_running_loop()
            first_token_ev = asyncio.Event()

            def _on_sentence(sent: str) -> None:
                loop.call_soon_threadsafe(first_token_ev.set)
                loop.call_soon_threadsafe(sent_q.put_nowait, sent)

            async def _filler_timer() -> None:
                try:
                    await asyncio.wait_for(first_token_ev.wait(), timeout=0.70)
                except asyncio.TimeoutError:
                    if not self._cancel_flag and self.voice_enabled:
                        await self.tts.play_thinking_filler()

            filler_task = asyncio.create_task(_filler_timer())

            async def _tts_consumer() -> None:
                first_audio = True
                while True:
                    sent = await sent_q.get()
                    if sent is None:
                        break
                    if self._cancel_flag:
                        break
                    if first_audio:
                        first_audio = False
                        self._transition(State.SPEAKING, "tts_stream", "Buggu...")
                    if self.voice_enabled:
                        await self.tts.synthesize_and_enqueue(sent)

            tts_task = asyncio.create_task(_tts_consumer())
            reply = await asyncio.to_thread(
                run_llm_streaming,
                cleaned,
                tid,
                _on_sentence,
                lambda: self._cancel_flag,
            )
            first_token_ev.set()
            if not filler_task.done():
                filler_task.cancel()
            await sent_q.put(None)
            await tts_task

            if reply == "__IGNORE__":
                enter_followup = False
                return

            memory.log_habit(cleaned, (reply or "")[:80], undone_or_corrected=False)
            if self.voice_enabled and self.tts.is_playing():
                await self.tts.wait_until_drained()

            low_reply = (reply or "").lower()
            needs_confirm = any(
                k in low_reply for k in (
                    "confirm bolo", "haan bolo", "bhejun?", "lagaun?", "delete karungi",
                    "kya message", "likhna hai?", "kya task", "kitni der", "timer lagana", "ek ghanta",
                )
            )
            enter_followup = bool(self._continuous_mode or needs_confirm)
        except asyncio.CancelledError:
            log_turn(tid, "ORCH", "Turn cancelled")
            raise
        except Exception as exc:
            log_turn(tid, "ORCH", f"Turn error: {exc}")
        finally:
            self.ducker.restore()
            self.post_event(Event(EventType.TURN_DONE, payload=enter_followup, turn_id=tid))
