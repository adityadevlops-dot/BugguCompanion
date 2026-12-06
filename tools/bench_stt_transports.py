"""Phase 4: measure Deepgram REST vs WebSocket on the same real utterance.

Decision input, not decoration: the live pipeline uses REST per segment and the
`DeepgramStreamSession` WebSocket class existed but was never called.  Before
changing transport behaviour we measure whether WS is actually faster or more
accurate for a whole 2-4 s utterance.

Requires DEEPGRAM_API_KEY (keyring or env) -> marked `cloud` when run via pytest;
this script is manual.

    .\\venv\\Scripts\\python.exe tools\\bench_stt_transports.py
"""

from __future__ import annotations

import asyncio
import statistics
import sys
import tempfile
import time
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np

from buggu import config
from buggu.stt import DeepgramStreamSession, _STT_ROUTER

PHRASE = "Buggu, open youtube and play Kesariya by Arijit Singh"
RUNS = 3


def synth_wav(text: str, path: Path) -> Path:
    """Render a sentence to 16 kHz mono WAV with the built-in Windows voice."""
    import win32com.client

    stream = win32com.client.Dispatch("SAPI.SpFileStream")
    stream.Open(str(path), 3, False)  # 3 = SSFMCreateForWrite
    voice = win32com.client.Dispatch("SAPI.SpVoice")
    voice.AudioOutputStream = stream
    voice.Speak(text)
    stream.Close()
    return path


def load_pcm16(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as wf:
        frames = wf.readframes(wf.getnframes())
        rate = wf.getframerate()
        channels = wf.getnchannels()
    pcm = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32767.0
    if channels > 1:
        pcm = pcm.reshape(-1, channels).mean(axis=1)
    if rate != config.SAMPLE_RATE:
        # Linear resample: adequate for a benchmark, not for production audio.
        n = int(round(len(pcm) * config.SAMPLE_RATE / rate))
        pcm = np.interp(np.linspace(0, len(pcm) - 1, n), np.arange(len(pcm)), pcm).astype(np.float32)
    return pcm


def main() -> int:
    key = config.DEEPGRAM_API_KEY
    if not key:
        print("DEEPGRAM_API_KEY missing (keyring/env) — cannot benchmark.")
        return 2

    tmp = Path(tempfile.mkdtemp(prefix="buggu_stt_bench_"))
    wav = synth_wav(PHRASE, tmp / "phrase.wav")
    audio = load_pcm16(wav)
    print(f"audio: {len(audio) / config.SAMPLE_RATE:.2f}s from {wav.name}")

    dg = next(p for p in _STT_ROUTER.providers if p.get("type") == "deepgram")
    from buggu.stt import pcm_to_wav

    wav_bytes = pcm_to_wav(audio)

    rest_times: list[float] = []
    rest_texts: list[str] = []
    for _ in range(RUNS):
        t = time.perf_counter()
        text, conf = _STT_ROUTER._transcribe_deepgram_rest(dg, wav_bytes)
        rest_times.append(time.perf_counter() - t)
        rest_texts.append(text)

    ws = DeepgramStreamSession(key, model=dg.get("model", "nova-3"), language=dg.get("language", "multi"))
    ws_times: list[float] = []
    ws_texts: list[str] = []

    async def _run_ws() -> None:
        for _ in range(RUNS):
            t = time.perf_counter()
            text, _conf = await ws.transcribe_stream_chunks(audio)
            ws_times.append(time.perf_counter() - t)
            ws_texts.append(text)

    asyncio.run(_run_ws())

    def _report(label: str, times: list[float], texts: list[str]) -> None:
        print(f"\n{label}: median {statistics.median(times):.2f}s  "
              f"min {min(times):.2f}s  max {max(times):.2f}s")
        for t, txt in zip(times, texts):
            print(f"  {t:.2f}s  {txt!r}")

    _report("REST", rest_times, rest_texts)
    _report("WebSocket", ws_times, ws_texts)

    def _exact(texts: list[str]) -> int:
        return sum(1 for t in texts if t.lower().strip() == rest_texts[0].lower().strip())

    print(f"\nagreement with REST run #1: REST {_exact(rest_texts)}/{RUNS}, WS {_exact(ws_texts)}/{RUNS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
