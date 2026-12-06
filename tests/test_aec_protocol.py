"""Automated echo/bleed test protocol for AEC3 + delay estimator + coherence gate.

Requires a microphone and calls a paid STT provider: ``live`` + ``cloud``.
"""

import pytest

pytestmark = [pytest.mark.live, pytest.mark.cloud]

import asyncio
import time
import numpy as np

from buggu import aec, audio_in, loopback, stt, orchestrator
from buggu.selftest import _make_speech_sample


def main() -> None:
    # 1. Verify AudioInputStream (WASAPI auto_convert or soxr)
    ai = audio_in.AudioInputStream()
    ai.open()
    time.sleep(0.4)
    f = ai.pop_frame()
    assert f is not None and len(f) == 512
    ai.close()
    print("AUDIO_IN_WASAPI_OR_SOXR_OK")

    # 2. Automated 3-volume speaker & headphone echo simulation
    user_speech = _make_speech_sample()
    rng = np.random.default_rng(42)
    # Simulated music/playback signal (2.5s @ 16kHz)
    t = np.arange(len(user_speech)) / 16000.0
    music = (0.5 * np.sin(2 * np.pi * 220 * t) + 0.3 * np.sin(2 * np.pi * 440 * t) + 0.1 * rng.standard_normal(len(t))).astype(np.float32)

    aec_proc = aec.OptionalAEC3()
    assert aec_proc.enabled, "AEC3 must be enabled"
    lb = loopback.LoopbackReference()

    for mode, bleed_gain, delay_ms in [("Headphones", 0.02, 180), ("Speakers", 0.45, 50)]:
        delay_samples = int(delay_ms * 16)
        aec_proc.maybe_recalibrate(mode, delay_ms)
        for level_name, vol in [("Low", 0.15), ("Mid", 0.45), ("High", 0.85)]:
            ref = music * vol
            delayed_echo = np.pad(ref[:-delay_samples], (delay_samples, 0)) * bleed_gain

            # Case A: Playback ONLY (no user speech) -> measure echo RMS reduction
            cleaned_no_speech = aec_proc.process(delayed_echo, ref)
            rms_before = float(np.sqrt(np.mean(delayed_echo ** 2))) + 1e-9
            rms_after = float(np.sqrt(np.mean(cleaned_no_speech ** 2))) + 1e-9
            atten_db = 20.0 * np.log10(rms_before / rms_after)

            # Case B: Playback + User Speech ("Hi Buggu, what is the time?")
            mixed = np.clip(delayed_echo + user_speech * 0.4, -1.0, 1.0)
            cleaned_with_speech = aec_proc.process(mixed, ref)
            out_rms = float(np.sqrt(np.mean(cleaned_with_speech ** 2)))

            print(f"{mode:<10} | Vol={level_name:<4} | EchoAtten={atten_db:+.1f} dB | SpeechOutRMS={out_rms:.4f}")

    # Test real STT on High-volume Speaker + User Speech after AEC3 (realistic speech level after filter warmup)
    ref_hi = music * 0.60
    echo_hi = np.pad(ref_hi[:-800], (800, 0)) * 0.35
    # Warm up adaptive filter on 1s of echo first
    aec_proc.process(echo_hi[:16000], ref_hi[:16000])
    mixed_hi = np.clip(echo_hi + user_speech * 0.85, -1.0, 1.0)
    cleaned_hi = aec_proc.process(mixed_hi, ref_hi)
    peak = float(np.max(np.abs(cleaned_hi)))
    if 0.01 < peak < 0.6:
        cleaned_hi = np.clip(cleaned_hi * (0.7 / peak), -1.0, 1.0)
    txt = stt.transcribe_segment(cleaned_hi, turn_id=777)
    print("HIGH_VOL_SPEAKER_AFTER_AEC3_STT:", repr(txt))
    assert orchestrator.is_wake_phrase(txt) or "what is the time" in txt.lower(), f"Speech missed after AEC3: {txt!r}"
    print("AEC3_PROTOCOL_ALL_OK")


if __name__ == "__main__":
    main()
