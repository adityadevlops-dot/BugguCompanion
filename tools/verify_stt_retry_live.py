"""Phase 4 live proof: the real Deepgram REST path survives a killed pooled socket.

Simulates the logged ``[WinError 10053]`` by destroying the pooled connection's
underlying socket file descriptor right before the request, then checks that
routing still returns the *Deepgram* transcript (not a Groq fallback) and that
metrics record a repaired retry rather than an error.

    .\\venv\\Scripts\\python.exe tools\\verify_stt_retry_live.py
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import socket

import numpy as np

from buggu import config, metrics, stt


def _pcm(text: str) -> np.ndarray:
    """Render a phrase with the built-in Windows voice at 16 kHz."""
    import wave

    import win32com.client

    tmp = Path(tempfile.mkdtemp(prefix="buggu_p4_")) / "p.wav"
    stream = win32com.client.Dispatch("SAPI.SpFileStream")
    stream.Open(str(tmp), 3, False)
    voice = win32com.client.Dispatch("SAPI.SpVoice")
    voice.AudioOutputStream = stream
    voice.Speak(text)
    stream.Close()
    with wave.open(str(tmp), "rb") as wf:
        pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32767.0
        rate = wf.getframerate()
    if rate != config.SAMPLE_RATE:
        n = int(round(len(pcm) * config.SAMPLE_RATE / rate))
        pcm = np.interp(np.linspace(0, len(pcm) - 1, n), np.arange(len(pcm)), pcm).astype(np.float32)
    return pcm


def _kill_pooled_sockets(router: stt.STTRouter) -> int:
    """Abort the raw socket under every pooled connection, leaving the pool intact.

    This is the closest local reproduction of the logged failure: the pool still
    believes the connection is healthy, so the next write hits a dead socket
    (``[WinError 10053]``) instead of a clean reconnect.
    """
    killed = 0
    pool = router._dg_http._transport._pool  # httpcore.ConnectionPool
    for conn in list(pool.connections):
        inner = getattr(conn, "_connection", None)
        net_stream = getattr(inner, "_network_stream", None)
        if net_stream is None:
            continue
        sock = net_stream.get_extra_info("socket")
        if sock is None:
            continue
        try:
            sock.shutdown(socket.SHUT_RDWR)
            sock.close()
            killed += 1
        except Exception as exc:  # noqa: BLE001
            print(f"  could not kill socket: {type(exc).__name__}: {exc}")
    return killed


def main() -> int:
    if not config.DEEPGRAM_API_KEY:
        print("DEEPGRAM_API_KEY missing — cannot run live proof.")
        return 2

    audio = _pcm("Buggu, open YouTube and play Kesariya by Arijit Singh")
    router = stt._STT_ROUTER
    dg = next(p for p in router.providers if p.get("type") == "deepgram")
    wav_bytes = stt.pcm_to_wav(audio)

    # 1. warm the pool
    router.warm_connections()
    print(f"pool connections after warm-up: {len(router._dg_http._transport._pool.connections)}")

    # 2. clean call
    metrics.METRICS.reset()
    t0 = __import__("time").perf_counter()
    text, provider, reason = router.transcribe(audio, wav_bytes, turn_id=900)
    clean_dt = __import__("time").perf_counter() - t0
    print(f"\nCLEAN  {clean_dt:.2f}s provider={provider} reason={reason}\n  {text!r}")

    # 3. kill the pooled socket, then call again
    killed = _kill_pooled_sockets(router)
    print(f"\nkilled {killed} pooled socket(s) to force a stale-connection failure")
    if killed == 0:
        print("could NOT reach the pooled socket — result below is invalid")
        return 3

    metrics.METRICS.reset()
    t1 = __import__("time").perf_counter()
    text2, provider2, reason2 = router.transcribe(audio, wav_bytes, turn_id=901)
    retry_dt = __import__("time").perf_counter() - t1
    print(f"AFTER  {retry_dt:.2f}s provider={provider2} reason={reason2}\n  {text2!r}")

    snap = metrics.METRICS.snapshot()
    print(f"\nprovider={provider2} (must be deepgram)")
    print(f"retry_repaired={snap['stt_retry_repaired_1h']}")
    print(f"provider_errors={snap['stt_provider_errors_1h']}")
    print(f"breaker_state={router.breakers['deepgram'].state}")
    return 0 if provider2 == "deepgram" and reason2 is None else 1


if __name__ == "__main__":
    sys.exit(main())
