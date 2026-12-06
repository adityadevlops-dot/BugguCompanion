"""Replay the committed wake fixtures through the *real* wake path.

This is the module behind self-test layer 5 and ``tools/wake_fixtures.py``.  It
exists so there is exactly one implementation of "does the wake gate hear a
wake word", used by the check, the debugging tool and the tests.

What "real" means here
----------------------
The audio is pushed through :meth:`WhisperWakeGate.process` in 32 ms frames,
exactly as :class:`buggu.dsp.DSPWorker` does, with the real Silero VAD doing the
phrase boundaries and the real faster-whisper model doing the decode.  Nothing
is stubbed.  What it therefore proves:

* the VAD accepts spoken words as speech,
* the segmenter closes the phrase and submits it,
* Whisper's transcript passes the shape matcher.

What it does **not** prove: that the gate hears *your* voice through *your*
microphone.  These fixtures are synthetic speech from Windows SAPI voices, and
room tone is synthesised noise.  Only ``tools/wake_live_test.py`` exercises the
real microphone, and only you can run that.

Why the fixtures are committed
------------------------------
A check that regenerates its own inputs on the fly cannot detect a regression in
the inputs.  Committed WAVs are small (about 420 KB total), diffable in size and
hash, and rebuildable with ``tools/make_wake_fixtures.py``.
"""

from __future__ import annotations

import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np

from .config import BASE_DIR, FRAME_SAMPLES, SAMPLE_RATE

FIXTURE_DIR = BASE_DIR / "assets" / "wake_fixtures"

# The same list ``tools/make_wake_fixtures.py`` writes.  Duplicated on purpose:
# the check must not depend on importing a tool, and a fixture added to one
# without the other should be obvious.
POSITIVE_FIXTURES = ("positive_hey_buggu.wav", "positive_buggu_pause_kar.wav")
NEGATIVE_FIXTURES = (
    "negative_hey_google.wav",
    "negative_background_speech.wav",
    "negative_silence.wav",
)
ALL_FIXTURES = POSITIVE_FIXTURES + NEGATIVE_FIXTURES

# Trailing quiet so the last syllable is complete before the gate closes a
# phrase.  Matches the pipeline: ``silence_end_sec`` is 0.55 s of quiet.
_TAIL_SILENCE_SEC = 1.0


@dataclass
class ReplayResult:
    name: str
    expected_wake: bool
    fired: bool
    decodes: int
    decode_ms: float
    transcript: str
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.fired == self.expected_wake and not self.error


def read_wav(path: Path) -> np.ndarray:
    """Load a fixture as 16 kHz mono float32, refusing anything else."""
    with wave.open(str(path), "rb") as wf:
        rate = wf.getframerate()
        channels = wf.getnchannels()
        width = wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())
    if rate != SAMPLE_RATE:
        raise ValueError(f"{path.name}: expected {SAMPLE_RATE} Hz, got {rate}")
    if channels != 1 or width != 2:
        raise ValueError(f"{path.name}: expected mono 16-bit, got {channels}ch/{width * 8}bit")
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def missing_fixtures(fixture_dir: Optional[Path] = None) -> list[str]:
    root = Path(fixture_dir or FIXTURE_DIR)
    return [name for name in ALL_FIXTURES if not (root / name).exists()]


def replay_fixture(gate, audio: np.ndarray, *, name: str = "") -> tuple[bool, dict]:
    """Push ``audio`` through ``gate.process`` frame by frame.

    Returns ``(fired, info)``.  ``gate.reset_stats()`` is called first so each
    fixture is a clean measurement: the gate's 2 s `cooldown` between detections
    is real product behaviour, but it would silently swallow a second fixture
    that fires within two seconds of the first, and a stale ``last_transcript``
    would attribute one fixture's words to another.

    The gate reports a hit on a *later* ``process`` call than the audio that
    caused it (the worker thread sets a flag).  After the audio is exhausted the
    loop therefore keeps pushing silence — and waits for the worker — until a
    fire appears or ``wait_idle`` says the queue is drained.
    """
    gate.reset_stats()
    fired = False
    tail = np.zeros(int(SAMPLE_RATE * _TAIL_SILENCE_SEC), dtype=np.float32)
    seq = np.concatenate([audio, tail])
    for i in range(0, len(seq) - FRAME_SAMPLES + 1, FRAME_SAMPLES):
        if gate.process(seq[i : i + FRAME_SAMPLES]):
            fired = True
            break
    if not fired:
        # Let the worker finish any in-flight decode, then poll for its flag.
        gate.wait_idle(timeout=15.0)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            if gate.process(np.zeros(FRAME_SAMPLES, dtype=np.float32)):
                fired = True
                break
            if gate.wait_idle(timeout=0.25):
                # Nothing queued and nothing decoding: a postponed flag would
                # already have been set, so one more process() settles it.
                if gate.process(np.zeros(FRAME_SAMPLES, dtype=np.float32)):
                    fired = True
                break
    stats = dict(gate.stats)
    return fired, {
        "decodes": stats.get("decodes", 0),
        "decode_ms": stats.get("avg_decode_ms", 0.0),
        "decode_cpu_pct": stats.get("decode_cpu_pct", 0.0),
        "transcript": stats.get("last_transcript", ""),
        "name": name,
    }


def run_fixtures(
    gate,
    fixture_dir: Optional[Path] = None,
    *,
    only: Optional[tuple[str, ...]] = None,
) -> list[ReplayResult]:
    """Replay every fixture through ``gate`` and return one result each."""
    root = Path(fixture_dir or FIXTURE_DIR)
    names = only or ALL_FIXTURES
    results: list[ReplayResult] = []
    for name in names:
        path = root / name
        expected = name in POSITIVE_FIXTURES
        if not path.exists():
            results.append(
                ReplayResult(name, expected, False, 0, 0.0, "", error="missing_fixture")
            )
            continue
        try:
            audio = read_wav(path)
        except Exception as exc:  # noqa: BLE001 - report, never crash the check
            results.append(ReplayResult(name, expected, False, 0, 0.0, "", error=str(exc)))
            continue
        fired, info = replay_fixture(gate, audio, name=name)
        results.append(
            ReplayResult(
                name=name,
                expected_wake=expected,
                fired=fired,
                decodes=int(info["decodes"]),
                decode_ms=float(info["decode_ms"]),
                transcript=str(info["transcript"]),
            )
        )
    return results


def summarise(results: list[ReplayResult]) -> str:
    """One-line summary for a check table: ``positives 2/2, negatives 0/3``."""
    pos = [r for r in results if r.expected_wake]
    neg = [r for r in results if not r.expected_wake]
    pos_ok = sum(1 for r in pos if r.fired and not r.error)
    neg_ok = sum(1 for r in neg if not r.fired and not r.error)
    return f"positives {pos_ok}/{len(pos)}, negatives {neg_ok}/{len(neg)}"


def detail(results: list[ReplayResult], engine: str, model_path: str) -> str:
    """The human line for layer 5: engine, model path, decode time, transcripts."""
    decodes = sum(r.decodes for r in results)
    # Per-decode wall time, averaged over the fixtures that actually decoded.
    # (Process CPU time would be higher and is reported separately by --metrics;
    # this number is what the user waits for.)
    decoded = [r for r in results if r.decodes]
    avg_ms = sum(r.decode_ms for r in decoded) / len(decoded) if decoded else 0.0
    parts = [
        f"engine={engine}",
        f"model={model_path}",
        f"decode={avg_ms:.0f}ms avg over {decodes} decode(s)",
        summarise(results),
    ]
    wrong = [r for r in results if not r.ok]
    if wrong:
        parts.append(
            "wrong="
            + ", ".join(
                f"{r.name}:{'fired' if r.fired else 'silent'}{'/err' if r.error else ''}"
                for r in wrong
            )
        )
    else:
        heard = next((r.transcript for r in results if r.expected_wake and r.transcript), "")
        if heard:
            parts.append(f"heard={heard!r}")
    return "; ".join(parts)
