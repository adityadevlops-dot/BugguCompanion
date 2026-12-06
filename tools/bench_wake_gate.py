"""Measure the Whisper wake gate on this machine, three conditions.

Not a unit test: it runs the real Silero VAD and the real faster-whisper model,
feeding them audio frame by frame in real time, and prints raw numbers plus a
JSON blob for the docs.

    python tools/bench_wake_gate.py                    # all three conditions
    python tools/bench_wake_gate.py --seconds 30
    python tools/bench_wake_gate.py --json out.json --only silence

Conditions
----------
``silence``  synthetic room tone (~-55 dBFS with a faint 50 Hz hum).  The gate
             should never call the model: this is the cost of an idle laptop.
``speech``   TTS sentences separated by natural pauses, i.e. a person talking
             nearby.  This is the normal case: a handful of decodes per minute.
``youtube``  TTS sentences separated by 1.2 s gaps: speech-heavy audio, the worst
             case that actually closes VAD segments.  **Simulated**: it is
             concatenated TTS, not a downloaded video (this machine has no ffmpeg
             and its YouTube CDN is unreachable).  It measures speech density,
             not a specific video.

Note that audio with **no** pause at all closes zero segments and therefore costs
zero decodes; that is measured, not assumed, and it is why ``youtube`` uses 1.2 s
gaps rather than 40 ms.

Why the numbers are reported the way they are
---------------------------------------------
CPU is process-wide ``psutil`` CPU percent over the measured wall time, not a
per-thread figure: the question is "what does this cost the laptop", and
ctranslate2's worker threads count.  Decode time is wall time per decode, which
is what the user waits for.  Wake-to-earcon latency needs the live orchestrator,
so it is measured separately by ``tools/wake_live_test.py``; what this tool adds
is the unavoidable floor (decode time) that no event dispatch can hide.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
import psutil  # noqa: E402

from buggu import config, dsp  # noqa: E402
from buggu.wake.whisper_gate import WhisperWakeGate  # noqa: E402

OUT_DEFAULT = config.BASE_DIR / "docs" / "WAKE_GATE_MEASUREMENTS.json"


def _tones(seconds: float) -> np.ndarray:
    rng = np.random.default_rng(11)
    audio = rng.normal(0.0, 0.0018, int(config.SAMPLE_RATE * seconds))
    t = np.arange(len(audio)) / config.SAMPLE_RATE
    audio += 0.0009 * np.sin(2 * np.pi * 50.0 * t)
    return np.clip(audio, -1, 1).astype(np.float32)


def _tts(text: str, voice: str = "en-IN-NeerjaNeural") -> np.ndarray:
    import edge_tts
    import miniaudio

    async def _gen() -> bytes:
        buf = bytearray()
        async for chunk in edge_tts.Communicate(text, voice).stream():
            if chunk["type"] == "audio":
                buf.extend(chunk["data"])
        return bytes(buf)

    mp3 = asyncio.run(_gen())
    decoded = miniaudio.decode(
        mp3, output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1,
        sample_rate=config.SAMPLE_RATE,
    )
    pcm = np.frombuffer(decoded.samples, dtype=np.int16).astype(np.float32) / 32768.0
    return _trim_silence(pcm)


def _trim_silence(audio: np.ndarray, threshold: float = 0.006) -> np.ndarray:
    """Remove Edge-TTS's own leading/trailing silence.

    It matters: a clip that ends with ~0.7 s of silence closes a VAD segment by
    itself, so "continuous speech" built from untrimmed clips is not continuous
    at all and the measurement silently measures the easy case.
    """
    frame = int(config.SAMPLE_RATE * 0.02)
    if len(audio) < frame:
        return audio
    energy = np.array(
        [np.sqrt(np.mean(audio[i : i + frame] ** 2)) for i in range(0, len(audio) - frame, frame)]
    )
    voiced = np.nonzero(energy >= threshold)[0]
    if voiced.size == 0:
        return audio
    margin = int(config.SAMPLE_RATE * 0.1)
    start = max(0, voiced[0] * frame - margin)
    end = min(len(audio), (voiced[-1] + 1) * frame + margin)
    return audio[start:end]


SENTENCES = [
    "The weather today is warm and a little humid, with a chance of rain in the evening.",
    "I checked the traffic on the way to work and it was busy near the market.",
    "Let me know if you want me to read that page out loud for you.",
    "The meeting starts at half past four in the afternoon, in the small room.",
]


def _speech_with_gaps(seconds: float, gap_sec: float = 0.9) -> np.ndarray:
    parts: list[np.ndarray] = []
    total = 0.0
    i = 0
    while total < seconds:
        clip = _tts(SENTENCES[i % len(SENTENCES)])
        parts.append(clip)
        total += len(clip) / config.SAMPLE_RATE
        gap = np.zeros(int(config.SAMPLE_RATE * gap_sec), dtype=np.float32)
        parts.append(gap)
        total += gap_sec
        i += 1
    return np.concatenate(parts)[: int(config.SAMPLE_RATE * seconds)]


def _continuous_speech(seconds: float, gap_sec: float = 1.2) -> np.ndarray:
    """Talk-track speech, whole sentences separated by realistic pauses.

    The pause length is the whole point, and it has to be measured rather than
    assumed.  Measured behaviour of the gate:

    * **No pause at all** -> the VAD never closes a segment, so the gate calls the
      model *zero* times.  Cheap, but it also means a wake word in the middle of
      unbroken narration is never decoded.
    * **Pause >= ``silence_end``** -> one segment per sentence, and each decode
      costs a fixed ~3 s of CPU no matter how long the segment is.  Fewer, larger
      segments are therefore *cheaper per minute* than many short ones.

    1.2 s is what a YouTube talk track sounds like between sentences: clearly
    longer than the 0.55 s close threshold, so segments really do close and the
    comparison against ``--silence-end`` is meaningful.
    """
    parts: list[np.ndarray] = []
    total = 0.0
    i = 0
    while total < seconds:
        clip = _tts(SENTENCES[i % len(SENTENCES)])
        parts.append(clip)
        total += len(clip) / config.SAMPLE_RATE
        gap = np.zeros(int(config.SAMPLE_RATE * gap_sec), dtype=np.float32)
        parts.append(gap)
        total += gap_sec
        i += 1
    return np.concatenate(parts)[: int(config.SAMPLE_RATE * seconds)]


def _warm_up() -> float:
    """One throwaway decode so the first measured condition is not model load.

    The measured cost of ``WhisperModel(...)`` is ~3 s of CPU on this laptop, and
    without this the first condition would report a CPU number that is mostly
    weight loading.  Trailing silence is appended so the segment actually closes;
    without it the warm-up submits nothing and measures nothing.
    """
    vad = dsp.SileroVADv5(str(config.SILERO_VAD_PATH))
    gate = WhisperWakeGate(model_name=config.WAKE_WHISPER_MODEL, vad=vad)
    audio = _tts("Warming up the wake gate with a short sentence.")
    audio = np.concatenate([audio, np.zeros(config.SAMPLE_RATE, dtype=np.float32)])
    t0 = time.perf_counter()
    for off in range(0, len(audio) - config.FRAME_SAMPLES + 1, config.FRAME_SAMPLES):
        gate.process(audio[off : off + config.FRAME_SAMPLES])
    gate.wait_idle(timeout=30.0)
    elapsed = time.perf_counter() - t0
    gate.close()
    return elapsed


def run_condition(
    name: str,
    audio: np.ndarray,
    *,
    cpu_threads: int,
    silence_end: float | None = None,
) -> dict:
    vad = dsp.SileroVADv5(str(config.SILERO_VAD_PATH))
    gate = WhisperWakeGate(
        model_name=config.WAKE_WHISPER_MODEL,
        vad=vad,
        silence_end_sec=silence_end or config.WAKE_WHISPER_SILENCE_END_SEC,
        cpu_threads=cpu_threads,
    )
    if not gate.available:
        return {"condition": name, "error": f"gate unavailable: {gate.error}"}

    proc = psutil.Process(os.getpid())
    proc.cpu_percent(None)  # reset the baseline sample
    started = time.perf_counter()
    frames = 0
    fires = 0
    # Real time: the DSP thread gets one 32 ms frame every 32 ms, so a
    # decode-free condition uses no CPU and a slow decode can fall behind
    # exactly as it does in the app.
    for off in range(0, len(audio) - config.FRAME_SAMPLES + 1, config.FRAME_SAMPLES):
        if gate.process(audio[off : off + config.FRAME_SAMPLES]):
            fires += 1
        frames += 1
        target = started + frames * config.FRAME_SAMPLES / config.SAMPLE_RATE
        lag = target - time.perf_counter()
        if lag > 0:
            time.sleep(lag)
    # Let the worker drain so its CPU is attributed to this condition.
    gate.wait_idle(timeout=30.0)
    wall = time.perf_counter() - started
    cpu_pct = proc.cpu_percent(None)
    stats = gate.stats
    decode_ms = list(gate._decode_ms)  # noqa: SLF001 - a bench may read raw samples
    audio_sec = len(audio) / config.SAMPLE_RATE
    gate.close()

    def _pct(values: list[float], q: float) -> float:
        if not values:
            return 0.0
        ordered = sorted(values)
        idx = min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))
        return round(ordered[idx], 1)

    return {
        "condition": name,
        "audio_sec": round(audio_sec, 1),
        "wall_sec": round(wall, 1),
        "realtime_factor": round(wall / audio_sec, 2) if audio_sec else 0.0,
        "cpu_pct_process": round(cpu_pct, 1),
        "frames": frames,
        "decodes": int(stats["decodes"]),
        "segments_submitted": int(stats["segments_submitted"]),
        "segments_skipped": int(stats["segments_skipped"]),
        "segments_per_hour": round(int(stats["segments_submitted"]) * 3600.0 / wall, 1) if wall else 0.0,
        "decode_ms_mean": round(statistics.mean(decode_ms), 1) if decode_ms else 0.0,
        "decode_ms_p50": _pct(decode_ms, 0.50),
        "decode_ms_p95": _pct(decode_ms, 0.95),
        "decode_ms_max": _pct(decode_ms, 1.0),
        "fires": fires,
        "cpu_threads": cpu_threads,
        "silence_end_sec": silence_end or config.WAKE_WHISPER_SILENCE_END_SEC,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seconds", type=float, default=20.0)
    parser.add_argument("--json", type=Path, default=None)
    parser.add_argument(
        "--only",
        choices=("silence", "speech", "youtube"),
        action="append",
        default=None,
    )
    parser.add_argument(
        "--cpu-threads",
        type=int,
        default=None,
        help="encoder threads for one decode (default: config, 1)",
    )
    parser.add_argument(
        "--silence-end",
        type=float,
        default=None,
        help="trailing quiet that closes a segment (default: config, 0.55 s)",
    )
    args = parser.parse_args(argv)
    cpu_threads = (
        args.cpu_threads if args.cpu_threads is not None else config.WAKE_WHISPER_CPU_THREADS
    )
    cpu_threads = max(0, cpu_threads)

    wanted = args.only or ["silence", "speech", "youtube"]
    builders = {
        "silence": lambda: _tones(args.seconds),
        "speech": lambda: _speech_with_gaps(args.seconds),
        "youtube": lambda: _continuous_speech(args.seconds),
    }

    print(
        f"engine=whisper:{config.WAKE_WHISPER_MODEL} seconds={args.seconds:.0f} "
        f"cpu_threads={cpu_threads}"
    )
    print("warming up the model (not counted)...", flush=True)
    warm = _warm_up()
    print(f"warm-up {warm:.1f}s")
    results = []
    for name in wanted:
        audio = builders[name]()
        result = run_condition(
            name, audio, cpu_threads=cpu_threads, silence_end=args.silence_end
        )
        results.append(result)
        if "error" in result:
            print(f"{name:10} ERROR {result['error']}")
            continue
        print(
            f"{name:10} cpu={result['cpu_pct_process']:5.1f}% "
            f"rtf={result['realtime_factor']:4.2f} "
            f"decodes={result['decodes']:3} "
            f"seg/h={result['segments_per_hour']:6.1f} "
            f"p50={result['decode_ms_p50']:6.1f}ms p95={result['decode_ms_p95']:6.1f}ms"
        )

    payload = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "machine": {
            "python": sys.version.split()[0],
            "cpu": os.cpu_count(),
        },
        "engine": f"whisper:{config.WAKE_WHISPER_MODEL}",
        "cpu_threads": cpu_threads,
        "silence_end_sec": args.silence_end or config.WAKE_WHISPER_SILENCE_END_SEC,
        "results": results,
    }
    out = args.json or OUT_DEFAULT
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"\nwrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
