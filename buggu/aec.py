"""Real WebRTC AEC3 via livekit.rtc.AudioProcessingModule (10ms frames, auto delay estimator)."""

from typing import Optional

import numpy as np

from .config import ENABLE_AEC3, SAMPLE_RATE
from .events import LOG

_FRAME_10MS = 160  # 10 ms at 16 kHz


class OptionalAEC3:
    """Echo cancellation + noise suppression using livekit.rtc.AudioProcessingModule."""

    def __init__(self) -> None:
        self.enabled = False
        self._apm = None
        self._rtc = None
        self.stream_delay_ms = 60
        self._last_device_name = ""

        if not ENABLE_AEC3:
            LOG.info("OptionalAEC3 is DISABLED by config (ENABLE_AEC3=False).")
            return

        try:
            from livekit import rtc

            self._rtc = rtc
            self._apm = rtc.AudioProcessingModule(
                echo_cancellation=True,
                noise_suppression=True,
                auto_gain_control=True,
            )
            self._apm.set_stream_delay_ms(self.stream_delay_ms)
            self.enabled = True
            LOG.info("OptionalAEC3 ENABLED via livekit.rtc.AudioProcessingModule (10ms frames)")
        except Exception as exc:
            LOG.error(f"ENABLE_AEC3=True but livekit.rtc failed to init: {exc}")

    def maybe_recalibrate(self, device_name: str, estimated_delay_ms: Optional[int]) -> None:
        if not self.enabled or self._apm is None:
            return
        if device_name and device_name != self._last_device_name:
            self._last_device_name = device_name
            default_delay = 180 if any(k in device_name.lower() for k in ("bluetooth", "jbl", "buds", "airdopes")) else 50
            self.stream_delay_ms = estimated_delay_ms if estimated_delay_ms is not None else default_delay
            self._apm.set_stream_delay_ms(self.stream_delay_ms)
            LOG.info(f"AEC3 recalibrated for device '{device_name}': delay={self.stream_delay_ms}ms")
        elif estimated_delay_ms is not None and abs(estimated_delay_ms - self.stream_delay_ms) >= 30:
            self.stream_delay_ms = estimated_delay_ms
            self._apm.set_stream_delay_ms(self.stream_delay_ms)
            LOG.info(f"AEC3 auto-adjusted delay={self.stream_delay_ms}ms")

    def process(self, mic_audio: np.ndarray, ref_audio: np.ndarray) -> np.ndarray:
        """Run 10ms reverse + near-end AEC3 processing over the segment."""
        if not self.enabled or self._apm is None or self._rtc is None:
            return mic_audio
        if ref_audio.size < _FRAME_10MS or mic_audio.size < _FRAME_10MS:
            return mic_audio

        rtc = self._rtc
        mic_pcm = np.clip(mic_audio * 32767.0, -32768, 32767).astype(np.int16)
        ref_aligned = ref_audio[-len(mic_pcm) :] if len(ref_audio) >= len(mic_pcm) else np.pad(ref_audio, (len(mic_pcm) - len(ref_audio), 0))
        ref_pcm = np.clip(ref_aligned * 32767.0, -32768, 32767).astype(np.int16)

        out_chunks: list[np.ndarray] = []
        n = (len(mic_pcm) // _FRAME_10MS) * _FRAME_10MS
        for i in range(0, n, _FRAME_10MS):
            rf = rtc.AudioFrame.create(SAMPLE_RATE, 1, _FRAME_10MS)
            np.frombuffer(rf.data, dtype=np.int16)[:] = ref_pcm[i : i + _FRAME_10MS]
            self._apm.process_reverse_stream(rf)

            nf = rtc.AudioFrame.create(SAMPLE_RATE, 1, _FRAME_10MS)
            np.frombuffer(nf.data, dtype=np.int16)[:] = mic_pcm[i : i + _FRAME_10MS]
            self._apm.process_stream(nf)
            out_chunks.append(np.frombuffer(nf.data, dtype=np.int16).astype(np.float32) / 32768.0)

        if n < len(mic_audio):
            out_chunks.append(mic_audio[n:])
        return np.concatenate(out_chunks) if out_chunks else mic_audio
