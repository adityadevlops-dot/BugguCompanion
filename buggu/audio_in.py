"""Always-open InputStream: WASAPI auto_convert at 16 kHz, or python-soxr ResampleStream fallback."""

import collections
import threading
import time
from typing import Optional

import numpy as np
import sounddevice as sd
import soxr

from .config import FRAME_SAMPLES, SAMPLE_RATE
from .events import LOG


class AudioInputStream:
    """Maintains a single always-open 16 kHz mono 32 ms InputStream for the app lifetime."""

    def __init__(self, ring_capacity: int = 300) -> None:
        self._ring: collections.deque[np.ndarray] = collections.deque(maxlen=ring_capacity)
        self._lock = threading.Lock()
        self._stream: Optional[sd.InputStream] = None
        self._running = False
        self._resampler: Optional[soxr.ResampleStream] = None
        self._pending = np.zeros(0, dtype=np.float32)
        self.overflow_count = 0
        self.last_frame_ts = time.monotonic()

    def _callback(self, indata: np.ndarray, frames: int, time_info, status) -> None:
        if status and status.input_overflow:
            self.overflow_count += 1

        mono = np.ascontiguousarray(indata[:, 0], dtype=np.float32)
        if self._resampler is not None:
            mono = self._resampler.resample_chunk(mono, last=False).astype(np.float32)

        buf = np.concatenate([self._pending, mono]) if self._pending.size else mono
        idx = 0
        n = len(buf)
        while idx + FRAME_SAMPLES <= n:
            if len(self._ring) == self._ring.maxlen:
                self.overflow_count += 1
            self._ring.append(buf[idx : idx + FRAME_SAMPLES].copy())
            idx += FRAME_SAMPLES
        self._pending = buf[idx:].copy() if idx < n else np.zeros(0, dtype=np.float32)
        self.last_frame_ts = time.monotonic()

    def _find_wasapi_input(self) -> Optional[int]:
        default_in = sd.default.device[0]
        default_name = sd.query_devices(default_in, "input")["name"].split("(")[0].strip().lower()
        for idx, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0:
                hostapi = sd.query_hostapis(d["hostapi"])["name"]
                if "WASAPI" in hostapi and default_name in d["name"].lower():
                    return idx
        return None

    def open(self) -> None:
        with self._lock:
            if self._stream is not None:
                return
            self._pending = np.zeros(0, dtype=np.float32)
            self._resampler = None

            # 1. Try WASAPI with auto_convert at 16 kHz directly
            wasapi_idx = self._find_wasapi_input()
            if wasapi_idx is not None:
                try:
                    self._stream = sd.InputStream(
                        device=wasapi_idx,
                        samplerate=SAMPLE_RATE,
                        channels=1,
                        blocksize=FRAME_SAMPLES,
                        dtype="float32",
                        extra_settings=sd.WasapiSettings(auto_convert=True),
                        callback=self._callback,
                    )
                    self._stream.start()
                    self._running = True
                    self.last_frame_ts = time.monotonic()
                    dev_name = sd.query_devices(wasapi_idx)["name"]
                    LOG.info(f"AudioInputStream opened via WASAPI auto_convert=True at 16kHz: [{wasapi_idx}] {dev_name}")
                    return
                except Exception as exc:
                    LOG.warning(f"WASAPI auto_convert 16kHz failed ({exc}); falling back to python-soxr.")
                    self._stream = None

            # 2. Fallback: native sample rate + python-soxr streaming ResampleStream
            in_idx = sd.default.device[0]
            dev_info = sd.query_devices(in_idx, "input")
            native_sr = int(dev_info.get("default_samplerate", SAMPLE_RATE))
            if native_sr != SAMPLE_RATE:
                self._resampler = soxr.ResampleStream(native_sr, SAMPLE_RATE, 1, dtype="float32")
            block = max(256, int(round(native_sr * (FRAME_SAMPLES / SAMPLE_RATE))))

            self._stream = sd.InputStream(
                device=in_idx,
                samplerate=native_sr,
                channels=1,
                blocksize=block,
                dtype="float32",
                callback=self._callback,
            )
            self._stream.start()
            self._running = True
            self.last_frame_ts = time.monotonic()
            LOG.info(
                f"AudioInputStream opened with soxr.ResampleStream: [{in_idx}] {dev_info['name']} "
                f"({native_sr}Hz -> {SAMPLE_RATE}Hz)"
            )

    def close(self) -> None:
        with self._lock:
            self._running = False
            if self._stream is not None:
                try:
                    self._stream.stop()
                    self._stream.close()
                except Exception:
                    pass
                self._stream = None
            self._resampler = None
            LOG.info("AudioInputStream closed")

    def reopen(self) -> None:
        LOG.warning("Supervisor reopening AudioInputStream...")
        self.close()
        time.sleep(0.2)
        self.open()

    def pop_frame(self) -> Optional[np.ndarray]:
        try:
            return self._ring.popleft()
        except IndexError:
            return None

    def clear_buffer(self) -> None:
        self._ring.clear()

    @property
    def is_open(self) -> bool:
        return self._running and self._stream is not None
