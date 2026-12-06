"""End-to-end self-test for Buggu (`python main.py --selftest`)."""

import asyncio
import re
import sys
import time

import numpy as np
import sounddevice as sd

from . import config, dsp, llm, orchestrator, stt, tts_out


def _make_speech_sample() -> np.ndarray:
    import edge_tts
    import miniaudio

    async def _gen() -> np.ndarray:
        comm = edge_tts.Communicate("Hi Buggu, what is the time?", "en-IN-NeerjaNeural")
        mp3 = bytearray()
        async for ch in comm.stream():
            if ch["type"] == "audio":
                mp3.extend(ch["data"])
        dec = miniaudio.decode(
            bytes(mp3),
            output_format=miniaudio.SampleFormat.SIGNED16,
            nchannels=1,
            sample_rate=16000,
        )
        return np.frombuffer(dec.samples, dtype=np.int16).astype(np.float32) / 32768.0

    return asyncio.run(_gen())


def _whisper_model_available(model_name: str) -> bool:
    """True when the offline wake model is already on this machine.

    Never downloads inside the self-test: a check must not depend on the network.
    """
    try:
        from faster_whisper.utils import download_model

        download_model(model_name, local_files_only=True)
        return True
    except Exception:  # noqa: BLE001 - absent model is a normal answer
        return False


def run_selftest() -> int:
    results: list[tuple[str, str, str]] = []

    # 1. Environment & packages
    pkgs = [
        "sounddevice", "onnxruntime", "miniaudio", "groq", "faster_whisper",
        "openai", "httpx", "pycaw", "winrt.windows.media.control", "PySide6", "mediapipe",
    ]
    missing = []
    for p in pkgs:
        try:
            __import__(p, fromlist=["*"])
        except Exception as exc:
            missing.append(f"{p}: {exc}")
    results.append((
        "1. Environment",
        "PASS" if not missing else "FAIL",
        f"Python {sys.version.split()[0]}, all {len(pkgs)} pkgs OK" if not missing else "; ".join(missing),
    ))

    # 2. Config & keys
    cfg_issues = []
    if not config.GROQ_API_KEY:
        cfg_issues.append("GROQ_API_KEY missing")
    if not config.SILERO_VAD_PATH.exists():
        cfg_issues.append("silero_vad.onnx missing")
    if not config.PICOVOICE_ACCESS_KEY and config.WAKE_ENGINE == "porcupine":
        cfg_issues.append("PICOVOICE_ACCESS_KEY missing while BUGGU_WAKE_ENGINE=porcupine")
    if config.WAKE_ENGINE == "whisper" and not _whisper_model_available(config.WAKE_WHISPER_MODEL):
        cfg_issues.append(f"offline wake model '{config.WAKE_WHISPER_MODEL}' not downloaded")
    results.append((
        "2. Config / Keys",
        "PASS" if config.GROQ_API_KEY and config.SILERO_VAD_PATH.exists() else "FAIL",
        "GROQ+Silero OK" + (f"; Warn: {', '.join(cfg_issues)}" if cfg_issues else ""),
    ))

    # 3. Mic input & frames/sec
    try:
        in_idx = sd.default.device[0]
        dev_name = sd.query_devices(in_idx)["name"]
        frames: list[np.ndarray] = []

        def _cb(indata, f, t, s):
            frames.append(indata[:, 0].copy())

        with sd.InputStream(samplerate=16000, channels=1, blocksize=512, dtype="float32", callback=_cb):
            time.sleep(1.0)
        fps = len(frames)
        ok_mic = fps >= 20 and "stereo mix" not in dev_name.lower()
        results.append(("3. Mic Input", "PASS" if ok_mic else "FAIL", f"[{in_idx}] {dev_name}, {fps} fps"))
    except Exception as exc:
        frames = []
        results.append(("3. Mic Input", "FAIL", str(exc)))

    # 4. Silero VAD
    try:
        vad = dsp.SileroVADv5(str(config.SILERO_VAD_PATH))
        speech = _make_speech_sample()
        probs = [vad.prob(speech[i : i + 512]) for i in range(0, len(speech) - 512, 512)]
        max_p = max(probs) if probs else 0.0
        results.append(("4. Silero VAD", "PASS" if max_p >= 0.5 else "FAIL", f"max_prob={max_p:.3f}"))
    except Exception as exc:
        speech = np.zeros(0, dtype=np.float32)
        results.append(("4. Silero VAD", "FAIL", str(exc)))

    # 5. Wake Word: local engine ladder (Porcupine -> offline Whisper) + regex
    try:
        porc_ok = bool(config.PICOVOICE_ACCESS_KEY and config.PORCUPINE_PPN_PATH.exists())
        whisper_ok = _whisper_model_available(config.WAKE_WHISPER_MODEL)
        regex_ok = all(
            orchestrator._WAKE_REGEX.search(s.lower())
            for s in ("Hi Buggu", "Hi Bugggu", "Hey Baggu")
        )
        if porc_ok:
            gate_state = "Porcupine keyword file present"
        elif whisper_ok:
            gate_state = f"offline Whisper '{config.WAKE_WHISPER_MODEL}' (no key, no cloud)"
        else:
            gate_state = "no local engine: orb click / hotkey only"
        results.append((
            "5. Wake Word",
            "PASS" if (regex_ok and (porc_ok or whisper_ok)) else "FAIL",
            f"{gate_state}; say 'Buggu' with no key press; strip regex={regex_ok}",
        ))
    except Exception as exc:
        results.append(("5. Wake Word", "FAIL", str(exc)))

    # 6. STT
    try:
        t0 = time.monotonic()
        txt = stt.transcribe_segment(speech, turn_id=999)
        dt = time.monotonic() - t0
        results.append(("6. STT (Groq)", "PASS" if bool(txt) else "FAIL", f"{dt:.2f}s -> {txt!r}"))
    except Exception as exc:
        results.append(("6. STT (Groq)", "FAIL", str(exc)))

    # 7. LLM + Tools
    try:
        t0 = time.monotonic()
        sents: list[str] = []
        rep = llm.run_llm_streaming("Mera system status check karke batao.", 999, sents.append, lambda: False)
        dt = time.monotonic() - t0
        results.append(("7. LLM + Tools", "PASS" if bool(rep) else "FAIL", f"{dt:.2f}s -> {rep[:60]!r}"))
    except Exception as exc:
        results.append(("7. LLM + Tools", "FAIL", str(exc)))

    # 8. TTS + sounddevice playback
    try:
        async def _tts_test() -> float:
            p = tts_out.PCMAudioPlayer()
            p.open()
            dur = await p.synthesize_and_enqueue("Self test complete.")
            await p.wait_until_drained(timeout=8.0)
            p.close()
            return dur

        dur = asyncio.run(_tts_test())
        results.append(("8. TTS Playback", "PASS" if dur > 0.2 else "FAIL", f"played {dur:.2f}s via sounddevice"))
    except Exception as exc:
        results.append(("8. TTS Playback", "FAIL", str(exc)))

    # 9. Phase 0 metrics: reason-coded counters with a rolling window
    try:
        from . import metrics

        m = metrics.Metrics()
        m.record_cloud_audio(metrics.UploadCause.IDLE_VAD, 2.0)
        m.record_cloud_audio(metrics.UploadCause.WAKE_TRIGGERED, 3.5)
        m.record_wake("porcupine")
        m.record_stt_drop(metrics.DropReason.HALLUCINATION)
        m.record_stt_provider_error("deepgram", OSError(10053, "aborted"))
        snap = m.snapshot()
        ok = (
            snap["cloud_audio_seconds_1h"].get("idle_vad") == 2.0
            and snap["cloud_audio_seconds_1h"].get("wake_triggered") == 3.5
            and snap["wake_events_1h"] == 1
            and snap["stt_dropped_by_1h"].get("hallucination") == 1
            and any("10053" in k for k in snap["stt_provider_errors_1h"])
        )
        # Keep the real snapshot file clean: write the row check into the logs dir
        # with a selftest-specific name instead of clobbering live counters.
        from pathlib import Path

        probe_path = Path(config.LOGS_DIR) / "metrics_selftest.json"
        ok = ok and m.write_snapshot(probe_path)
        try:
            probe_path.unlink(missing_ok=True)
        except Exception:
            pass
        results.append((
            "9. Metrics",
            "PASS" if ok else "FAIL",
            f"causes={sorted(snap['cloud_audio_seconds_1h'])} window={int(snap['window_sec'])}s snapshot_written={ok}",
        ))
    except Exception as exc:
        results.append(("9. Metrics", "FAIL", str(exc)))

    # 10. Pytest smoke suite (hermetic tests only; skips live markers)
    try:
        import subprocess

        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-m", "not live and not cloud"],
            cwd=str(config.BASE_DIR),
            capture_output=True,
            text=True,
            timeout=300,
        )
        tail = [ln for ln in (proc.stdout or proc.stderr or "").strip().splitlines() if ln.strip()]
        summary = tail[-1] if tail else "no output"
        results.append(("10. Pytest", "PASS" if proc.returncode == 0 else "FAIL", summary[:110]))
    except Exception as exc:
        results.append(("10. Pytest", "FAIL", str(exc)))

    print("\n=== BUGGU SELF-TEST RESULTS ===")
    print(f"{'Layer':<18} | {'Status':<6} | Detail")
    print("-" * 78)
    failed = 0
    for layer, status, detail in results:
        if status == "FAIL":
            failed += 1
        print(f"{layer:<18} | {status:<6} | {detail}")
    print("-" * 78)
    return 1 if failed else 0
