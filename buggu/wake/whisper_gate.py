"""Offline "Buggu" wake gate â€” local Whisper, no cloud, no key, no keyboard.

Why not Porcupine
-----------------
Picovoice was declined and the AccessKey / ``.ppn`` keyword file are absent, so
the only wake path used to be a global hotkey, which needs a keyboard.

Why not Vosk
------------
Measured on 56 real spoken clips (``docs/PHASE_10_REPORT.md``): Vosk's small
English model never once wrote "Buggu" â€” it produced "google", "buge you",
"bugger", "pucku", "we'll go".  Its grammar mode collapsed every input to
"hey"/"hi"/"[unk]".  Recall 0/16.

Why Whisper
-----------
faster-whisper ``base.en`` writes the wake word as "Buggo", "Bugu", "BUGU",
"Boogoo", "Bagu", "Baku".  With the shape matcher below it measured:

    recall 15/16 (94%)   false positives 0/40 near-miss words

Real-time behaviour (measured on this laptop, 2026-12)
-----------------------------------------------------
One short phrase costs **~0.8-0.9 s wall and ~2.9-3.1 s of CPU** on
``base.en`` int8 with auto threads.  Five measurements shape this class, all
reproduced by ``tools/bench_wake_gate.py``:

* **Decode cost does not depend on window length.**  Measured 0.5 s through 31 s
  of input: wall 770-960 ms, CPU 2900-3450 ms, flat.  Whisper pads every input to
  a 30 s mel window, so one decode is one encoder pass regardless of how much
  audio it holds.  Trimming a long segment therefore saves *nothing* and only
  loses the wake word.  (``chunk_length`` was measured too: no gain, and it
  breaks longer inputs.)
* **Cost is proportional to the number of decodes**, and a decode happens once
  per VAD-closed phrase.  The honest throttle is "phrases per hour", not "length
  of a phrase".
* **Silence costs nothing.**  A window is only submitted when Silero says the
  frames are speech; an empty room never calls the model (~1.6 % CPU over 20 s of
  room tone, 0 decodes).
* **Unbroken speech is never decoded.**  A phrase closes only after
  ``silence_end_sec`` of quiet.  Measured: 20 s of speech with no pause, 0
  decodes.  A wake word spoken over a video/call is therefore missed.  Sliding
  windows do recover it (measured: the wake word found at 4 overlap offsets), but
  at ~1 decode/second, ~10x the cost; measured and deliberately not shipped.
  This is a documented limitation, not a silent behaviour.
* **Decoding happens on a worker thread.**  ``process(frame)`` only buffers and
  returns in microseconds, so VAD, segmentation and barge-in keep their timing.
  ``process`` reports a hit one or more frames after the audio that caused it,
  which is exactly how Porcupine's event lag behaves.

"youtube" in the bench is concatenated TTS, not a downloaded video: this machine
has no ffmpeg and the YouTube CDN is unreachable from it.  It measures
speech-heavy audio, not a specific video.

Thread count
------------
``cpu_threads`` is the one lever with a real, measured effect, and it trades
latency against total CPU (base.en int8, 3 s window):

    threads  wall_ms  cpu_ms
        1      1408    1594
        2       919    2031
        3       745    2172
        4       627    2516

Default is 0 = let faster-whisper decide, which is what the app has always used;
changing it silently would change wake latency.  Set
``BUGGU_WAKE_CPU_THREADS=2`` to cut CPU roughly a third at the cost of ~300 ms.


Privacy
-------
Same hard rule as before: this is a *local* detector.  Nothing is sent
anywhere until the orchestrator arms a capture after the keyword fires.
"""

from __future__ import annotations

import queue
import re
import threading
import time
from typing import Any, Callable, Optional

import numpy as np

from ..config import FRAME_SAMPLES, SAMPLE_RATE
from ..events import LOG

# Words that share the wake word's sound shape but are ordinary English.  Every
# entry here was measured as a real Whisper output for a near-miss clip.
_BANNED = frozenset({
    "bug", "bugs", "bugger", "buggy", "bugle", "bag", "bags", "back", "beg",
    "big", "book", "books", "burger", "burgers", "boogie", "boogy", "bogus",
    "boggle", "pug", "pugs", "google", "goku", "good", "morning", "hung",
    "feeling", "form", "fog", "fuck", "buck", "bucky", "bunga", "bung",
    "puck", "pucku", "boko", "bengal", "pokemon", "book", "bake", "bike",
    "pack", "pick", "peak", "poke", "park",
})

# Greetings Whisper glues onto the wake word ("hi-boo-goo", "heybuggu").
_GREETING_PREFIXES = ("hey", "hi", "hello", "ok", "okay")


def normalise_words(text: str) -> list[str]:
    """Lowercase, un-hyphenate, strip punctuation, and split pet-name prefixes.

    Whisper writes the wake word attached to a greeting ("Hi-boo-goo",
    "hi buggu"), so a token that starts with a greeting is also emitted without
    it.  Only the greeting is stripped â€” the wake word itself is never altered.
    """
    joined = re.sub(r"(\w)-(\w)", r"\1\2", text.lower())
    joined = re.sub(r"[^a-z\s']", " ", joined)
    words: list[str] = []
    for w in joined.split():
        w = w.strip("'")
        if not w:
            continue
        words.append(w)
        for prefix in _GREETING_PREFIXES:
            if w.startswith(prefix) and len(w) > len(prefix) + 2:
                words.append(w[len(prefix):])
                break
    return words


def is_wake_word(word: str) -> bool:
    """True when a single recognised token sounds like "Buggu".

    Shape (measured, not invented): leading /b/, a back vowel u/o/a among the
    next three letters, and a /g/ or /k/ among the next three.  That accepts
    buggo, bugu, boogoo, baga, baku, bagu; it rejects bug, bag, big, book,
    burger, google, boogie, pug, fog.
    """
    w = word.lower()
    if len(w) < 4 or len(w) > 6 or w in _BANNED:
        return False
    if w[0] != "b":
        return False
    tail = w[1:4]
    if not any(c in "uoa" for c in tail):
        return False
    return any(c in "gk" for c in tail)


def transcript_has_wake(text: str) -> bool:
    return any(is_wake_word(w) for w in normalise_words(text))


def _record_segment(seconds: float, *, submitted: bool) -> None:
    """Best-effort metrics hook; never let telemetry break the audio path."""
    try:
        from ..metrics import record_wake_segment

        record_wake_segment(seconds, submitted=submitted)
    except Exception:  # noqa: BLE001 - metrics are optional at import time
        pass


class WhisperWakeGate:
    """Local wake-word detector with the same surface as ``PorcupineGate``.

    ``process(frame)`` is called for every 32 ms DSP frame and never blocks on
    the model.  The worker thread owns the Whisper session.
    """

    def __init__(
        self,
        model_name: str = "base.en",
        vad: Any = None,
        vad_threshold: float = 0.55,
        silence_end_sec: float = 0.55,
        min_peak: float = 0.010,
        sensitivity_awake: float = 0.55,
        sensitivity_sleeping: float = 0.60,
        cpu_threads: Optional[int] = None,
    ) -> None:
        self.error: str = ""
        self._model: Any = None
        self._vad = vad
        self._vad_threshold = float(vad_threshold)
        self._mode = "awake"
        self._sensitivity_awake = float(sensitivity_awake)
        self._sensitivity_sleeping = float(sensitivity_sleeping)
        self._silence_end = int(SAMPLE_RATE * silence_end_sec)
        self._min_peak = float(min_peak)
        self._model_name = model_name

        # The one measured lever that changes cost: see "Thread count" in the
        # module docstring.  0 = let faster-whisper pick (historical default).
        if cpu_threads is None:
            from ..config import WAKE_WHISPER_CPU_THREADS

            cpu_threads = WAKE_WHISPER_CPU_THREADS
        self._cpu_threads = max(0, int(cpu_threads))
        # Ring size for the phrase buffer: 6 s is enough for one VAD-closed
        # phrase plus pre-roll.  A segment cannot be longer than this because
        # Silero closes it after ``silence_end_sec`` of quiet.
        self._buf_keep = int(SAMPLE_RATE * 6.0)

        self._lock = threading.Lock()
        self._buf = np.zeros(0, dtype=np.float32)
        self._in_speech = False
        self._quiet_run = 0
        self._detected = threading.Event()
        self._closed = False
        self._last_fire = 0.0
        self._cooldown_sec = 2.0

        self._q: queue.Queue[Optional[np.ndarray]] = queue.Queue(maxsize=1)
        self._thread: Optional[threading.Thread] = None
        self._decode_ms: list[float] = []
        self._declines: list[float] = []
        self._decodes = 0
        self._skipped_silent = 0
        self._segments_submitted = 0
        self._segments_dropped = 0
        self._decode_cpu_ms = 0.0
        self._decode_wall_ms = 0.0
        self._last_submit_ts = 0.0
        self._last_decode_ts = 0.0
        self._last_speech_ts = 0.0
        self._last_transcript = ""
        self._decoding = threading.Event()

        try:
            from faster_whisper import WhisperModel

            model_kwargs = {}
            if self._cpu_threads > 0:
                model_kwargs["cpu_threads"] = self._cpu_threads
            self._model = WhisperModel(
                model_name,
                device="cpu",
                compute_type="int8",
                num_workers=1,
                **model_kwargs,
            )
            self._thread = threading.Thread(target=self._worker, name="BugguWake", daemon=True)
            self._thread.start()
            threads = str(self._cpu_threads) if self._cpu_threads else "auto"
            LOG.info(
                f"Wake gate: offline Whisper '{model_name}' ready "
                f"(silence_end={silence_end_sec:.2f}s, cpu_threads={threads}, "
                "decoded off the DSP thread, no cloud until wake)."
            )
        except Exception as exc:  # noqa: BLE001 - startup must never fail hard
            self.error = f"init_error:{type(exc).__name__}"
            LOG.error(f"Wake gate: offline Whisper init failed ({exc}).")

    @property
    def available(self) -> bool:
        return self._model is not None

    @property
    def engine_name(self) -> str:
        return "whisper"

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def cpu_threads(self) -> int:
        return self._cpu_threads

    @property
    def last_fire_ts(self) -> float:
        """Monotonic timestamp of the last detection ``process`` reported."""
        return self._last_fire

    @property
    def last_submit_ts(self) -> float:
        """When the most recent segment was handed to the worker (start of lag)."""
        return self._last_submit_ts

    @property
    def last_speech_ts(self) -> float:
        """Last frame that was classified as speech (when the user stopped)."""
        return self._last_speech_ts

    def set_mode(self, mode: str) -> None:
        self._mode = "sleeping" if str(mode).lower() == "sleeping" else "awake"

    # ------------------------------------------------------------- statistics
    @property
    def stats(self) -> dict[str, float]:
        with self._lock:
            n = len(self._decode_ms)
            avg = sum(self._decode_ms) / n if n else 0.0
            cpu = 100.0 * self._decode_cpu_ms / self._decode_wall_ms if self._decode_wall_ms else 0.0
            return {
                "decodes": float(self._decodes),
                "silent_skips": float(self._skipped_silent),
                "segments_submitted": float(self._segments_submitted),
                "segments_dropped": float(self._segments_dropped),
                "segments_skipped": float(self._skipped_silent),
                "avg_decode_ms": avg,
                "decode_cpu_pct": cpu,
                "decode_cpu_ms": self._decode_cpu_ms,
                "decode_wall_ms": self._decode_wall_ms,
                "cpu_threads": float(self._cpu_threads),
                "last_transcript": self._last_transcript,
            }

    def wait_idle(self, timeout: float = 10.0) -> bool:
        """Block until the worker has no queued or in-flight decode.

        Needed by the self-test and by any offline harness: ``process`` returns
        before the model has finished, so "no wake fired yet" is not the same as
        "the gate decided there was no wake".
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._q.empty() and not self._decoding.is_set():
                return True
            time.sleep(0.01)
        return False

    def reset_stats(self) -> None:
        """Clear counters and the debounce, for offline replay only.

        Two things would otherwise make a fixture run lie:

        * the 2 s cooldown after a detection, which swallows a *different*
          fixture that fires within two seconds (real behaviour, wrong for a
          back-to-back replay);
        * ``last_transcript``, which is the previous decode's text when a later
          fixture never reached the model at all (a silent fixture), so the
          result would name the wrong audio.

        Never call this while the app is running: it discards live telemetry.
        """
        with self._lock:
            self._decode_ms.clear()
            self._decodes = 0
            self._skipped_silent = 0
            self._segments_submitted = 0
            self._segments_dropped = 0
            self._decode_cpu_ms = 0.0
            self._decode_wall_ms = 0.0
            self._last_transcript = ""
            self._last_fire = 0.0

    # ------------------------------------------------------------------- gate
    def process(self, frame_float32: np.ndarray) -> bool:
        """Buffer one 32 ms frame; return True only when a wake was detected.

        Utterance boundaries come from Silero VAD (the same model the DSP worker
        already runs), not from raw energy: per-frame energy cut "Hey Buggu" in
        half, and sliding fixed windows decoded partial words ("book" became a
        wake once).  Whisper therefore always sees a whole phrase, with
        ``silence_end_sec`` of trailing quiet so the last syllable is complete.

        Known limitation (measured, see docs/WAKE_GATE.md): a phrase only closes
        after ``silence_end_sec`` of quiet.  Speech that never pauses — a video
        talk track, a call — is therefore one endless run and is never decoded,
        which means a wake word spoken over it is missed.  Sliding windows do
        recover it, but at roughly one decode per second, which is ~10x the
        steady-state cost; that trade was measured and not shipped.
        """
        if self._model is None:
            return False
        if self._detected.is_set():
            self._detected.clear()
            return True

        frame = np.asarray(frame_float32, dtype=np.float32)
        with self._lock:
            self._buf = np.concatenate([self._buf, frame])
            keep = self._buf_keep
            if len(self._buf) > keep:
                self._buf = self._buf[-keep:]

            is_speech = self._frame_is_speech(frame)
            if is_speech:
                self._in_speech = True
                self._quiet_run = 0
                # Last moment the user was actually speaking: the honest start of
                # "wake -> earcon", since the silence_end wait is unavoidable.
                self._last_speech_ts = time.monotonic()
                return False
            if not self._in_speech:
                self._skipped_silent += 1
                # Room tone: keep only the pre-roll tail.
                self._buf = self._buf[-int(SAMPLE_RATE * 0.5) :]
                return False

            self._quiet_run += len(frame)
            if self._quiet_run < self._silence_end:
                return False
            window = self._buf.copy()
            self._in_speech = False
            self._quiet_run = 0
            self._buf = np.zeros(0, dtype=np.float32)
        if float(np.max(np.abs(window))) < self._min_peak:
            return False
        self._submit(window)
        return False

    def _frame_is_speech(self, frame: np.ndarray) -> bool:
        """Silero probability, with an energy floor so digital silence is cheap."""
        if float(np.sqrt(np.mean(frame**2))) < 0.004:
            return False
        if self._vad is None:
            return True
        try:
            return float(self._vad.prob(frame)) >= self._vad_threshold
        except Exception:  # noqa: BLE001 - never kill the DSP thread
            return True

    def _submit(self, audio: np.ndarray) -> None:
        with self._lock:
            self._segments_submitted += 1
        accepted = True
        submit_ts = time.monotonic()
        self._last_submit_ts = submit_ts
        item = (audio, submit_ts)
        try:
            self._q.put_nowait(item)
        except queue.Full:
            # Replace the stale snapshot: newest audio matters most.  This is
            # still one submitted segment, not two, which is why the metric is
            # recorded once, after the queue has settled.
            try:
                self._q.get_nowait()
            except queue.Empty:
                pass
            try:
                self._q.put_nowait(item)
            except queue.Full:
                accepted = False
        if not accepted:
            with self._lock:
                self._segments_dropped += 1
        _record_segment(len(audio) / SAMPLE_RATE, submitted=accepted)

    def _worker(self) -> None:
        while not self._closed:
            try:
                item = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                break
            # Backwards compatible with a bare ndarray: tests and older callers
            # put audio directly on the queue.
            if isinstance(item, tuple):
                audio, submit_ts = item
            else:
                audio, submit_ts = item, time.monotonic()
            self._decoding.set()
            try:
                if self._decode(audio):
                    self._last_submit_ts = submit_ts
                    self._detected.set()
            finally:
                self._decoding.clear()

    def _decode(self, audio: np.ndarray) -> bool:
        t0 = time.perf_counter()
        # ``process_time`` is process-wide CPU (all threads), which is what a
        # decode actually costs.  ``thread_time`` was wrong here: ctranslate2
        # runs on its own thread pool, so the calling thread's CPU time reported
        # ~16 ms for a decode that burned ~800 ms.
        cpu0 = time.process_time()
        text = ""
        try:
            segments, _ = self._model.transcribe(
                audio,
                language="en",
                beam_size=1,
                vad_filter=False,
                condition_on_previous_text=False,
            )
            text = " ".join(s.text for s in segments).strip()
        except Exception as exc:  # noqa: BLE001 - never kill the worker
            LOG.warning(f"Wake gate: decode error ({type(exc).__name__}: {exc}).")
            return False
        dt_ms = (time.perf_counter() - t0) * 1000.0
        cpu_ms = (time.process_time() - cpu0) * 1000.0
        with self._lock:
            self._decode_ms.append(dt_ms)
            if len(self._decode_ms) > 50:
                self._decode_ms.pop(0)
            self._decodes += 1
            self._decode_cpu_ms += cpu_ms
            self._decode_wall_ms += dt_ms
            self._last_decode_ts = time.monotonic()
            self._last_transcript = text
        try:
            from ..metrics import record_wake_decode

            record_wake_decode(dt_ms, 100.0 * cpu_ms / dt_ms if dt_ms else 0.0)
        except Exception:  # noqa: BLE001 - metrics must never break the worker
            pass
        if not text or not transcript_has_wake(text):
            return False
        # The cooldown must be stamped here, not only when process() reports the
        # hit: two segments can finish decoding before the DSP thread calls
        # process() again, and without this both would fire.
        now = time.monotonic()
        if now - self._last_fire < self._cooldown_sec:
            return False
        self._last_fire = now
        LOG.info(f"Wake gate: heard the wake word in {text!r} ({dt_ms:.0f} ms).")
        return True

    def close(self) -> None:
        self._closed = True
        try:
            self._q.put_nowait(None)
        except queue.Full:
            pass
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        self._thread = None
        self._model = None
