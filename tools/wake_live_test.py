"""Live microphone wake test for Buggu.  **You have to run this yourself.**

Why this script exists
----------------------
Everything in ``--selftest`` and ``tools/bench_wake_gate.py`` replays audio
files.  Files prove the decoder works; they cannot prove that *your* microphone
hears *your* voice.  Only a live run can answer that, and only a person can say
"that was a real attempt" — so the pass/fail numbers here come from you pressing
a key, not from the tool guessing.

What it measures
----------------
* **20 normal-voice attempts** — say "Hey Buggu" normally.
* **20 quiet-voice attempts** — say it the way you would at night.
* **20 attempts with YouTube playing** — same room, video talking.
* **15 minutes of ambient** — video playing or just the room; every wake in that
  window is a false wake (you were not speaking).

For every attempt it records whether the gate fired and how long it took from
"the gate submitted audio" to "the earcon started", which is the part that makes
a wake word feel fast or broken.

Privacy
-------
Nothing is uploaded and no audio is written to disk: the buffer is decoded in
memory and discarded.  The JSON report contains counts, latencies and the device
name only.  No transcripts either — a transcript is speech content.

Usage
-----
    python tools/wake_live_test.py
    python tools/wake_live_test.py --ambient-minutes 5 --attempts 5   # quick run
    python tools/wake_live_test.py --list-devices

Keys during a trial
-------------------
    Enter   start the trial (the gate opens, you speak)
    s       skip this trial (e.g. you coughed)
    q       quit and still write the report

Keys during the ambient phase
----------------------------
    q       stop the ambient phase early and write the report
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

from buggu import config, dsp  # noqa: E402
from buggu.wake.whisper_gate import WhisperWakeGate  # noqa: E402

REPORT_PATH = config.BASE_DIR / "docs" / "WAKE_LIVE_TEST.json"

# A trial gives up after this long.  Long enough to think, short enough that a
# missed trial does not stall the run.
TRIAL_TIMEOUT_SEC = 8.0
# The gate reports a hit on the frame *after* the decode finishes, so the trial
# keeps feeding a little silence after the user stops.
TRIAL_TAIL_SEC = 1.5


@dataclass
class Trial:
    kind: str
    index: int
    fired: bool
    latency_ms: float
    skipped: bool = False


@dataclass
class PhaseResult:
    kind: str
    trials: list[Trial] = field(default_factory=list)

    @property
    def attempted(self) -> list[Trial]:
        return [t for t in self.trials if not t.skipped]

    @property
    def hits(self) -> int:
        return sum(1 for t in self.attempted if t.fired)

    @property
    def misses(self) -> int:
        return len(self.attempted) - self.hits

    @property
    def hit_rate(self) -> float:
        n = len(self.attempted)
        return 100.0 * self.hits / n if n else 0.0

    def latencies(self) -> list[float]:
        return [t.latency_ms for t in self.attempted if t.fired]


def _list_devices() -> int:
    import sounddevice as sd

    print(sd.query_devices())
    print("\nDefault input:", sd.query_devices(kind="input")["name"])
    return 0


def _key(timeout: float) -> str:
    """Wait up to ``timeout`` for one keypress; '' on timeout (Windows only)."""
    import msvcrt

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ("\r", "\n"):
                return "enter"
            if ch in ("\x03", "\x1b"):
                return "q"
            return ch.lower()
        time.sleep(0.01)
    return ""


def _earcon(freq: float = 880.0, ms: float = 120.0) -> np.ndarray:
    """A short local chime.

    Deliberately local: measuring wake -> earcon must not include a network TTS
    call, or the number would measure the internet, not the gate.
    """
    n = int(config.SAMPLE_RATE * ms / 1000.0)
    t = np.arange(n) / config.SAMPLE_RATE
    envelope = np.minimum(1.0, np.minimum(t / 0.005, (n / config.SAMPLE_RATE - t) / 0.02))
    wave = 0.18 * np.sin(2 * np.pi * freq * t) * np.clip(envelope, 0.0, 1.0)
    return wave.astype(np.float32)


class LiveGate:
    """Microphone -> real VAD -> real Whisper gate, with an earcon on a hit."""

    def __init__(self, gate: WhisperWakeGate, device: int | None) -> None:
        import sounddevice as sd

        self._sd = sd
        self._gate = gate
        self._device = device
        self._earcon = _earcon()
        self.fires: list[float] = []          # monotonic timestamps of hits
        self.latencies_ms: list[float] = []   # LAST SPEECH -> earcon (what you feel)
        self.decode_latencies_ms: list[float] = []  # submit -> earcon
        self._last_submit_seen = 0.0
        self._stream = None
        self._play_buffer: np.ndarray | None = None
        self._play_pos = 0
        self._play_started = 0.0
        self.callback_status_errors = 0

    # ------------------------------------------------------------- lifecycle
    def start(self) -> None:
        self._stream = self._sd.Stream(
            samplerate=config.SAMPLE_RATE,
            blocksize=config.FRAME_SAMPLES,
            dtype="float32",
            channels=1,
            device=self._device,
            callback=self._callback,
        )
        self._stream.start()

    def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

    # --------------------------------------------------------------- audio
    def _callback(self, indata, outdata, frames, time_info, status) -> None:  # noqa: ANN001
        if status:
            # Never print or allocate from the audio callback: count it.
            self.callback_status_errors += 1
        frame = indata[:, 0].copy()
        fired = self._gate.process(frame)
        if fired:
            now = time.monotonic()
            self.fires.append(now)
            submit_ts = self._gate.last_submit_ts
            speech_ts = self._gate.last_speech_ts or submit_ts
            if now > self._last_submit_seen:
                self._last_submit_seen = now
                # Earcon starts on this very buffer: the honest "user hears it"
                # moment, with no network in the path.  Two numbers are kept
                # because they answer different questions: from the last speech
                # frame (what the user feels, including the silence_end wait) and
                # from the submit (how much of that is decode).
                self._play_buffer = self._earcon
                self._play_pos = 0
                self._play_started = now
                self.latencies_ms.append((now - speech_ts) * 1000.0)
                self.decode_latencies_ms.append((now - submit_ts) * 1000.0)

        if self._play_buffer is not None:
            remaining = len(self._play_buffer) - self._play_pos
            take = min(remaining, frames)
            outdata[:take, 0] = self._play_buffer[self._play_pos : self._play_pos + take]
            if take < frames:
                outdata[take:, 0] = 0.0
            self._play_pos += take
            if self._play_pos >= len(self._play_buffer):
                self._play_buffer = None
        else:
            outdata[:, 0] = 0.0

    # --------------------------------------------------------------- trials
    def run_trial(self, timeout: float = TRIAL_TIMEOUT_SEC) -> bool:
        """Feed the mic until a wake fires, the user stops, or time runs out."""
        self.fires.clear()
        self.latencies_ms.clear()
        self.decode_latencies_ms.clear()
        self._last_submit_seen = 0.0
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.fires:
                break
            if _key(0.05) == "q":
                raise KeyboardInterrupt
            time.sleep(0.02)
        if self.fires:
            # Let the tail settle so a delayed hit is not counted as a miss.
            time.sleep(0.2)
            return True
        return False

    def ambient(self, seconds: float) -> tuple[int, float]:
        """Count wakes with nobody speaking.  Returns (fires, elapsed)."""
        self.fires.clear()
        start = time.monotonic()
        while time.monotonic() - start < seconds:
            if _key(0.05) == "q":
                break
            time.sleep(0.05)
        return len(self.fires), time.monotonic() - start


def _report(payload: dict) -> None:
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"\nwrote {REPORT_PATH}")


def _summary(payload: dict) -> str:
    lines = []
    for phase in payload["phases"]:
        if "hit_rate" in phase:
            lat = phase.get("latency_p50_ms")
            lat_s = f"{lat:.0f} ms p50" if lat is not None else "n/a"
            lines.append(
                f"{phase['kind']:16} hit {phase['hit_rate']:5.1f}% "
                f"({phase['hits']}/{phase['attempted']})  latency {lat_s}"
            )
        else:
            lines.append(
                f"{phase['kind']:16} false wakes {phase['false_wakes']} "
                f"in {phase['minutes']:.1f} min"
            )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--attempts", type=int, default=20, help="attempts per voice phase")
    parser.add_argument(
        "--ambient-minutes", type=float, default=15.0, help="false-wake observation time"
    )
    parser.add_argument("--device", type=int, default=None, help="input device index")
    parser.add_argument("--list-devices", action="store_true")
    parser.add_argument("--json", type=Path, default=REPORT_PATH)
    args = parser.parse_args(argv)

    if args.list_devices:
        return _list_devices()

    print(
        "This test uses your microphone.  Windows may ask for permission the first\n"
        "time; allow it, then restart the test if the mic stream fails.\n"
        "No audio is uploaded and nothing is written to disk except counts.\n"
    )
    print("Building the wake gate (this loads Whisper)...", flush=True)
    gate = WhisperWakeGate(
        model_name=config.WAKE_WHISPER_MODEL,
        vad=dsp.SileroVADv5(str(config.SILERO_VAD_PATH)),
        silence_end_sec=config.WAKE_WHISPER_SILENCE_END_SEC,
        cpu_threads=config.WAKE_WHISPER_CPU_THREADS,
    )
    if not gate.available:
        print(f"FAILED: offline Whisper did not start ({gate.error}).", file=sys.stderr)
        print("Run `python tools/fetch_models.py` first.", file=sys.stderr)
        return 2
    print(
        f"Engine: whisper:{gate.model_name}, cpu_threads="
        f"{gate.cpu_threads or 'auto'}, silence_end="
        f"{config.WAKE_WHISPER_SILENCE_END_SEC:.2f}s\n"
    )

    live = LiveGate(gate, args.device)
    try:
        live.start()
    except Exception as exc:  # noqa: BLE001 - the user needs a plain message
        print(f"Could not open the microphone: {exc}", file=sys.stderr)
        print("Try `python tools/wake_live_test.py --list-devices`.", file=sys.stderr)
        gate.close()
        return 2

    payload: dict = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "engine": f"whisper:{gate.model_name}",
        "cpu_threads": gate.cpu_threads,
        "silence_end_sec": config.WAKE_WHISPER_SILENCE_END_SEC,
        "device": str(live._sd.query_devices(args.device or live._sd.default.device[0])["name"]),
        "attempts_per_phase": args.attempts,
        "phases": [],
    }

    PHASES = [
        ("normal-voice", "Say 'Hey Buggu' in a normal voice."),
        ("quiet-voice", "Say 'Hey Buggu' quietly, the way you would at night."),
        ("youtube-playing", "Start a YouTube video, then say 'Hey Buggu' over it."),
    ]

    interrupted = False
    try:
        for kind, instruction in PHASES:
            result = PhaseResult(kind)
            print(f"\n=== {kind}: {args.attempts} attempts ===")
            print(instruction)
            print("Enter = start the attempt, s = skip, q = quit\n")
            for i in range(1, args.attempts + 1):
                print(f"[{i}/{args.attempts}] press Enter when ready... ", end="", flush=True)
                key = _key(600.0)
                if key == "q":
                    interrupted = True
                    break
                if key == "s":
                    print("skipped\n")
                    result.trials.append(Trial(kind, i, False, 0.0, skipped=True))
                    continue
                print("listening...", end="", flush=True)
                fired = live.run_trial()
                latency = live.latencies_ms[0] if live.latencies_ms else 0.0
                decode_latency = live.decode_latencies_ms[0] if live.decode_latencies_ms else 0.0
                result.trials.append(Trial(kind, i, fired, latency))
                if fired:
                    print(f" HIT (speech->earcon {latency:.0f} ms, decode {decode_latency:.0f} ms)\n")
                else:
                    print(" miss\n")
            attempts = result.attempted
            lats = result.latencies()
            payload["phases"].append(
                {
                    "kind": kind,
                    "attempted": len(attempts),
                    "hits": result.hits,
                    "misses": result.misses,
                    "hit_rate": round(result.hit_rate, 1),
                    "latency_p50_ms": round(statistics.median(lats), 1) if lats else None,
                    "latency_p95_ms": (
                        round(sorted(lats)[min(len(lats) - 1, int(round(0.95 * (len(lats) - 1))))], 1)
                        if lats
                        else None
                    ),
                    "skipped": len(result.trials) - len(attempts),
                }
            )
            if interrupted:
                break

        if not interrupted:
            seconds = args.ambient_minutes * 60.0
            print(
                f"\n=== ambient: {args.ambient_minutes:.0f} min ==="
                "\nLeave the room as it normally is (video playing is fine) and do NOT\n"
                "say the wake word.  Press q to stop early.\n"
            )
            fires, elapsed = live.ambient(seconds)
            payload["phases"].append(
                {
                    "kind": "ambient",
                    "minutes": round(elapsed / 60.0, 2),
                    "false_wakes": fires,
                    "false_wakes_per_hour": round(fires * 3600.0 / elapsed, 1) if elapsed else 0.0,
                }
            )
    except KeyboardInterrupt:
        interrupted = True
        print("\nStopped. Writing the partial report.")
    finally:
        live.stop()
        gate.close()

    payload["interrupted"] = interrupted
    payload["callback_status_errors"] = live.callback_status_errors
    print("\n" + _summary(payload))
    out = args.json
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"\nwrote {out}")
    print(
        "\nRead it like this: hit rate is recall for YOUR voice; a miss is a wake\n"
        "word the app would not have heard.  False wakes in ambient are the ones\n"
        "that wake the assistant for no reason."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
