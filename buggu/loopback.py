"""WASAPI loopback capture with python-soxr resampling, delay estimator, and coherence gate."""

import collections
import threading
import time
from typing import Optional

import numpy as np
import soxr

from .config import LOOPBACK_COHERENCE_THRESHOLD, SAMPLE_RATE
from .events import LOG


class LoopbackReference:
    """Captures Windows speaker output via WASAPI loopback (soxr resampled to 16 kHz)."""

    def __init__(self, history_seconds: float = 10.0) -> None:
        self._buf: collections.deque[np.ndarray] = collections.deque(maxlen=400)
        self._lock = threading.Lock()
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self.current_device_name = ""

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="BugguLoopback", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    def _loop(self) -> None:
        try:
            import pyaudiowpatch as pyaudio
        except Exception as exc:
            LOG.warning(f"pyaudiowpatch unavailable ({exc}); loopback gate disabled.")
            return

        pa = pyaudio.PyAudio()
        stream = None
        try:
            dev = pa.get_default_wasapi_loopback()
            self.current_device_name = dev["name"]
            src_rate = int(dev["defaultSampleRate"])
            channels = int(dev["maxInputChannels"])
            chunk = max(512, int(src_rate * 0.032))
            resampler = (
                soxr.ResampleStream(src_rate, SAMPLE_RATE, 1, dtype="float32")
                if src_rate != SAMPLE_RATE
                else None
            )

            stream = pa.open(
                format=pyaudio.paInt16,
                channels=channels,
                rate=src_rate,
                frames_per_buffer=chunk,
                input=True,
                input_device_index=dev["index"],
            )
            LOG.info(f"LoopbackReference started (soxr): {dev['name']} ({src_rate}Hz -> 16kHz)")

            while self._running:
                raw = stream.read(chunk, exception_on_overflow=False)
                pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                if channels > 1:
                    pcm = pcm.reshape(-1, channels).mean(axis=1)
                if resampler is not None:
                    pcm = resampler.resample_chunk(pcm, last=False).astype(np.float32)
                with self._lock:
                    self._buf.append(pcm)
        except Exception as exc:
            LOG.warning(f"LoopbackReference stopped: {exc}")
        finally:
            if stream is not None:
                try:
                    stream.stop_stream()
                    stream.close()
                except Exception:
                    pass
            pa.terminate()

    def get_recent(self, num_samples: int) -> np.ndarray:
        with self._lock:
            if not self._buf:
                return np.zeros(0, dtype=np.float32)
            joined = np.concatenate(list(self._buf))
        if len(joined) > num_samples:
            return joined[-num_samples:]
        return joined

    def estimate_delay_ms(self, mic_audio: np.ndarray, ref_audio: np.ndarray) -> Optional[int]:
        """Estimate acoustic delay (0..350 ms) between loopback reference and mic via cross-correlation."""
        if mic_audio.size < 1600 or ref_audio.size < mic_audio.size:
            return None
        ref_rms = float(np.sqrt(np.mean(np.square(ref_audio))))
        if ref_rms < 0.004:
            return None

        hop = 160  # 10ms resolution
        mic_env = self._envelope(mic_audio, hop)
        ref_env = self._envelope(ref_audio, hop)
        if len(mic_env) < 5 or len(ref_env) <= len(mic_env):
            return None

        best_corr = 0.0
        best_lag_frames = 0
        n = len(mic_env)
        mic_norm = mic_env - np.mean(mic_env)
        mic_std = float(np.linalg.norm(mic_norm))
        if mic_std < 1e-6:
            return None

        # Search backwards from latest alignment (0 to 350ms = 0..35 frames)
        end_idx = len(ref_env) - n
        start_idx = max(0, end_idx - 35)
        for i in range(start_idx, end_idx + 1):
            win = ref_env[i : i + n]
            win_norm = win - np.mean(win)
            denom = mic_std * float(np.linalg.norm(win_norm))
            if denom > 1e-6:
                corr = float(np.dot(mic_norm, win_norm) / denom)
                if corr > best_corr:
                    best_corr = corr
                    best_lag_frames = end_idx - i

        if best_corr >= 0.40:
            return int(best_lag_frames * 10)
        return None

    def is_playback_bleed(self, mic_audio: np.ndarray) -> tuple[bool, float]:
        """Second-stage coherence gate: return (is_bleed, score)."""
        if mic_audio.size < 640:
            return False, 0.0

        ref = self.get_recent(len(mic_audio) + SAMPLE_RATE)
        if ref.size < len(mic_audio):
            return False, 0.0

        ref_rms = float(np.sqrt(np.mean(np.square(ref))))
        if ref_rms < 0.002:
            return False, 0.0

        hop = 320
        mic_env = self._envelope(mic_audio, hop)
        ref_env = self._envelope(ref, hop)
        if len(mic_env) < 4 or len(ref_env) < len(mic_env):
            return False, 0.0

        mic_norm = mic_env - np.mean(mic_env)
        mic_std = float(np.linalg.norm(mic_norm))
        if mic_std < 1e-6:
            return False, 0.0

        best = 0.0
        n = len(mic_norm)
        for i in range(0, len(ref_env) - n + 1):
            win = ref_env[i : i + n]
            win_norm = win - np.mean(win)
            denom = mic_std * float(np.linalg.norm(win_norm))
            if denom > 1e-6:
                corr = float(np.dot(mic_norm, win_norm) / denom)
                if corr > best:
                    best = corr

        return best >= LOOPBACK_COHERENCE_THRESHOLD, best

    @staticmethod
    def _envelope(sig: np.ndarray, hop: int) -> np.ndarray:
        usable = (len(sig) // hop) * hop
        if usable == 0:
            return np.zeros(0, dtype=np.float32)
        blocks = sig[:usable].reshape(-1, hop)
        return np.sqrt(np.mean(np.square(blocks), axis=1))
