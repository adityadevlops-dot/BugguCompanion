"""Config-driven streaming TTS (Deepgram Aura raw PCM HTTP/2 + edge-tts fallback) with PCM cache."""

import asyncio
import os
import queue
import re
import threading
import time
from typing import Optional

import edge_tts
import httpx
import miniaudio
import numpy as np
import sounddevice as sd
import yaml

from .config import BASE_DIR, BUGGU_VOICE, resolve_api_key
from .events import LOG

TTS_SAMPLE_RATE = 24000
_EMOJI_RE = re.compile(r"[\U00010000-\U0010ffff\u2600-\u27bf\ufe0f\u200d]+", flags=re.UNICODE)

_PRECACHE_PHRASES = (
    "Yes, tell me!",
    "Haan, ek second.",
    "Done!",
    "On it!",
    "Paused!",
    "Playing!",
    "Closed!",
    "Opening!",
    "Switched!",
    "Next!",
    "Previous!",
    "Muted!",
    "Volume up!",
    "Volume down!",
    "Camera on!",
    "Camera off!",
    "Got it!",
)


class PCMAudioPlayer:
    """Always-open sounddevice OutputStream fed from a bounded PCM queue (config-driven TTS)."""

    def __init__(self, sample_rate: int = TTS_SAMPLE_RATE) -> None:
        self.sample_rate = sample_rate
        self._pcm_q: queue.Queue[np.ndarray] = queue.Queue(maxsize=500)
        self._stream: Optional[sd.OutputStream] = None
        self._current_chunk: Optional[np.ndarray] = None
        self._offset = 0
        self._lock = threading.Lock()
        self._last_callback_ts = 0.0
        self._device_name = ""
        self._pcm_cache: dict[str, np.ndarray] = {}
        self._earcon_pcm = self._build_earcon()

        with open(BASE_DIR / "providers.yaml", "r", encoding="utf-8") as f:
            tcfg = (yaml.safe_load(f) or {}).get("tts", {})
        self.tts_provider = tcfg.get("provider", "deepgram_aura")
        self.dg_model = tcfg.get("deepgram_model", "aura-2-thalia-en")
        self.edge_voice = tcfg.get("edge_voice", BUGGU_VOICE)
        self.stream_tts = bool(tcfg.get("stream_edge_tts", True))
        self._dg_key = resolve_api_key("DEEPGRAM_API_KEY")
        self._http = httpx.AsyncClient(
            http2=True,
            timeout=httpx.Timeout(10.0, connect=1.5),
            limits=httpx.Limits(max_keepalive_connections=4, keepalive_expiry=60.0),
        )

    def _build_earcon(self) -> np.ndarray:
        sr = self.sample_rate
        n1 = int(sr * 0.045)
        t1 = np.arange(n1) / sr
        w1 = np.hanning(n1) * np.sin(2 * np.pi * 660.0 * t1)
        w2 = np.hanning(n1) * np.sin(2 * np.pi * 880.0 * t1)
        chime = np.concatenate([w1, w2]) * 0.18
        return np.clip(chime * 32767.0, -32768, 32767).astype(np.int16)

    def play_earcon(self) -> None:
        self.enqueue_pcm(self._earcon_pcm)

    def open(self) -> None:
        with self._lock:
            if self._stream is not None:
                return
            try:
                self._device_name = str(sd.query_devices(kind="output").get("name", ""))
            except Exception:
                self._device_name = ""
            self._last_callback_ts = time.monotonic()
            self._stream = sd.OutputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="int16",
                blocksize=1024,
                callback=self._callback,
            )
            self._stream.start()
            LOG.info(f"PCMAudioPlayer OutputStream opened on '{self._device_name}' (24kHz mono int16, provider={self.tts_provider})")

    def ensure_healthy(self) -> None:
        """Reopen OutputStream automatically if Windows default output device changed (e.g. Bluetooth disconnect) or stalled."""
        try:
            cur_dev = str(sd.query_devices(kind="output").get("name", ""))
        except Exception:
            cur_dev = self._device_name
        stalled = self._stream is None or not getattr(self._stream, "active", False) or (time.monotonic() - self._last_callback_ts) > 0.6
        dev_changed = bool(cur_dev and self._device_name and cur_dev != self._device_name)
        if stalled or dev_changed:
            LOG.info(f"PCMAudioPlayer reopening stream (stalled={stalled}, dev_changed={dev_changed}: '{self._device_name}' -> '{cur_dev}')")
            self.close()
            self.open()

    def close(self) -> None:
        with self._lock:
            self.flush()
            if self._stream is not None:
                try:
                    self._stream.stop()
                    self._stream.close()
                except Exception:
                    pass
                self._stream = None

    def _callback(self, outdata: np.ndarray, frames: int, time_info, status) -> None:
        self._last_callback_ts = time.monotonic()
        out = np.zeros((frames, 1), dtype=np.int16)
        written = 0
        while written < frames:
            if self._current_chunk is None:
                try:
                    self._current_chunk = self._pcm_q.get_nowait()
                    self._offset = 0
                except queue.Empty:
                    break
            avail = len(self._current_chunk) - self._offset
            need = frames - written
            take = min(avail, need)
            out[written : written + take, 0] = self._current_chunk[self._offset : self._offset + take]
            self._offset += take
            written += take
            if self._offset >= len(self._current_chunk):
                self._current_chunk = None
                self._offset = 0
        outdata[:] = out

    def flush(self) -> None:
        while not self._pcm_q.empty():
            try:
                self._pcm_q.get_nowait()
            except queue.Empty:
                break
        self._current_chunk = None
        self._offset = 0

    def is_playing(self) -> bool:
        return self._current_chunk is not None or not self._pcm_q.empty()

    def enqueue_pcm(self, pcm_int16: np.ndarray) -> None:
        self.ensure_healthy()
        step = 4096
        for i in range(0, len(pcm_int16), step):
            chunk = pcm_int16[i : i + step]
            while True:
                try:
                    self._pcm_q.put(chunk, timeout=0.2)
                    break
                except queue.Full:
                    if self._stream is None:
                        return

    async def _stream_deepgram_pcm(self, text: str, on_first_audio=None) -> float:
        url = (
            f"https://api.deepgram.com/v1/speak?model={self.dg_model}"
            f"&encoding=linear16&sample_rate={self.sample_rate}&container=none"
        )
        total_samples = 0
        rem = b""
        first = True
        async with self._http.stream(
            "POST",
            url,
            headers={"Authorization": f"Token {self._dg_key}", "Content-Type": "application/json"},
            json={"text": text},
        ) as r:
            r.raise_for_status()
            async for chunk in r.aiter_bytes(chunk_size=4096):
                data = rem + chunk
                usable = (len(data) // 2) * 2
                rem = data[usable:]
                if usable > 0:
                    pcm = np.frombuffer(data[:usable], dtype=np.int16).copy()
                    self.enqueue_pcm(pcm)
                    total_samples += len(pcm)
                    if first:
                        first = False
                        if on_first_audio:
                            on_first_audio()
        return total_samples / float(self.sample_rate)

    async def _decode_edge_tts(self, text: str) -> Optional[np.ndarray]:
        comm = edge_tts.Communicate(text, self.edge_voice, rate="+10%")
        mp3_buf = bytearray()
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                mp3_buf.extend(chunk["data"])
        if not mp3_buf:
            return None
        decoded = miniaudio.decode(
            bytes(mp3_buf),
            output_format=miniaudio.SampleFormat.SIGNED16,
            nchannels=1,
            sample_rate=self.sample_rate,
        )
        return np.frombuffer(decoded.samples, dtype=np.int16).copy()

    async def _stream_edge_tts(self, text: str, on_first_audio=None) -> float:
        """Stream edge-tts MP3 and play each decodable block as it arrives.

        Measured: the first MP3 bytes arrive at ~1.0 s, but the whole clip is
        only done at ~1.5 s, and ``miniaudio.decode`` on a truncated MP3 throws.
        So a growing prefix is decoded with a *fallback*: keep the last
        successful frame boundary and play every PCM sample exactly once.

        Frame boundaries are found by decoding the accumulated prefix; the
        number of samples already queued is subtracted, so the same audio is
        never played twice.
        """
        comm = edge_tts.Communicate(text, self.edge_voice, rate="+10%")
        buf = bytearray()
        played_samples = 0
        first = True
        async for chunk in comm.stream():
            if chunk["type"] != "audio":
                continue
            buf.extend(chunk["data"])
            if len(buf) < 1200:
                continue
            try:
                decoded = miniaudio.decode(
                    bytes(buf),
                    output_format=miniaudio.SampleFormat.SIGNED16,
                    nchannels=1,
                    sample_rate=self.sample_rate,
                )
            except Exception:
                # Truncated MP3 mid-frame: wait for more bytes.
                continue
            pcm = np.frombuffer(decoded.samples, dtype=np.int16)
            if len(pcm) <= played_samples:
                continue
            fresh = pcm[played_samples:].copy()
            played_samples = len(pcm)
            self.enqueue_pcm(fresh)
            if first:
                first = False
                if on_first_audio:
                    on_first_audio()
        return played_samples / float(self.sample_rate)

    async def synthesize_and_enqueue(self, text: str, on_first_audio=None) -> float:
        clean = _EMOJI_RE.sub("", text).replace("*", "").strip()
        # Strip non-Latin scripts (Devanagari/Telugu) that en-IN-NeerjaExpressiveNeural cannot pronounce
        clean = re.sub(r"[^\x20-\x7e\u2018\u2019\u201c\u201d\u2013\u2014]+", " ", clean)
        clean = " ".join(clean.split())
        if not clean:
            return 0.0
        key = clean.lower()
        if key in self._pcm_cache:
            pcm = self._pcm_cache[key]
            self.enqueue_pcm(pcm)
            if on_first_audio:
                on_first_audio()
            return len(pcm) / float(self.sample_rate)

        if self.tts_provider == "deepgram_aura" and self._dg_key:
            try:
                return await self._stream_deepgram_pcm(clean, on_first_audio=on_first_audio)
            except Exception as exc:
                LOG.warning(f"Deepgram TTS failed ({exc}), falling back to edge-tts")

        if self.stream_tts:
            try:
                return await self._stream_edge_tts(clean, on_first_audio=on_first_audio)
            except Exception as exc:
                LOG.warning(f"edge_tts stream failed for {clean[:40]!r}: {exc}; decoding whole clip")

        try:
            pcm = await self._decode_edge_tts(clean)
        except Exception as exc:
            LOG.warning(f"edge_tts failed for {clean[:40]!r}: {exc}")
            return 0.0
        if pcm is None:
            return 0.0
        self.enqueue_pcm(pcm)
        if on_first_audio:
            on_first_audio()
        return len(pcm) / float(self.sample_rate)

    async def warm_wake_pcm(self) -> None:
        missing = [p for p in _PRECACHE_PHRASES if p.lower() not in self._pcm_cache]
        if not missing:
            return

        async def _load(phrase: str) -> None:
            try:
                pcm = await self._decode_edge_tts(phrase)
                if pcm is not None:
                    self._pcm_cache[phrase.lower()] = pcm
            except Exception as exc:
                LOG.warning(f"TTS precache failed for {phrase!r}: {exc}")

        await asyncio.gather(*(_load(p) for p in missing))
        LOG.info(f"TTS pre-cached {len(self._pcm_cache)} instant phrases")

    async def play_wake_ack(self, on_first_audio=None) -> float:
        return await self.synthesize_and_enqueue("Yes, tell me!", on_first_audio=on_first_audio)

    async def play_thinking_filler(self) -> float:
        return await self.synthesize_and_enqueue("Haan, ek second.")

    async def wait_until_drained(self, timeout: float = 25.0) -> None:
        deadline = time.monotonic() + timeout
        while self.is_playing() and time.monotonic() < deadline:
            if (time.monotonic() - self._last_callback_ts) > 1.5:
                LOG.warning("PCMAudioPlayer callback stalled during playback; flushing and reopening stream.")
                self.close()
                self.open()
                break
            await asyncio.sleep(0.05)
