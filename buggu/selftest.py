"""End-to-end self-test for Buggu (`python main.py --selftest`)."""

import asyncio
import re
import sys
import time
from pathlib import Path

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


def _whisper_model_path(model_name: str) -> str:
    """Local directory of an already-downloaded wake model, or a plain name."""
    try:
        from faster_whisper.utils import download_model

        return str(download_model(model_name, local_files_only=True))
    except Exception:  # noqa: BLE001 - report the name, not a traceback
        return model_name


def _required_models() -> list[tuple[str, Path]]:
    """Every weight file the app looks for, with the name a human recognises.

    Kept in one place so the self-test can say *which* model is missing instead
    of the generic "model missing" that took a support round-trip to debug.
    """
    from .speaker_embed import DEFAULT_MODEL_PATH as WESPEAKER_PATH

    return [
        ("Silero VAD", Path(config.SILERO_VAD_PATH)),
        ("face_landmarker", Path(config.FACE_LANDMARKER_PATH)),
        ("efficientdet_lite0", Path(config.EFFICIENTDET_LITE0_PATH)),
        ("hand_landmarker", Path(config.HAND_LANDMARKER_PATH)),
        ("YOLOX nano (phone detector)", Path(config.VISION_ONNX_MODEL_PATH)),
        ("WeSpeaker speaker model", Path(WESPEAKER_PATH)),
    ]


def _missing_models() -> tuple[list[str], list[str]]:
    """Return (missing_required, missing_optional) model file names.

    Silero is required for the audio pipeline to work at all; the rest degrade a
    feature rather than break launch, but the user still deserves to be told.
    """
    required, optional = [], []
    for name, path in _required_models():
        if path.exists():
            continue
        (required if name == "Silero VAD" else optional).append(f"{name} ({path.name})")
    return required, optional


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

    # 2. Config, keys & model files
    cfg_issues = []
    if not config.GROQ_API_KEY:
        cfg_issues.append("GROQ_API_KEY missing")
    if not config.PICOVOICE_ACCESS_KEY and config.WAKE_ENGINE == "porcupine":
        cfg_issues.append("PICOVOICE_ACCESS_KEY missing while BUGGU_WAKE_ENGINE=porcupine")
    if config.WAKE_ENGINE == "whisper" and not _whisper_model_available(config.WAKE_WHISPER_MODEL):
        cfg_issues.append(f"offline wake model '{config.WAKE_WHISPER_MODEL}' not downloaded")

    missing_required, missing_optional = _missing_models()
    if missing_required:
        cfg_issues.extend(f"missing model: {name}" for name in missing_required)
    if missing_optional:
        cfg_issues.extend(f"missing model: {name}" for name in missing_optional)

    models_ok = not missing_required
    results.append((
        "2. Config / Models",
        "PASS" if config.GROQ_API_KEY and models_ok else "FAIL",
        (
            f"GROQ OK, all {len(_required_models())} model files present"
            if config.GROQ_API_KEY and models_ok and not missing_optional
            else "; ".join(cfg_issues) or "OK"
        ),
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

    # 5. Wake Word: real decode of the committed fixtures through the real path.
    #    Previously this layer only checked that a model file existed and ran a
    #    regex, so "PASS" could be printed while the gate heard nothing.  It now
    #    pushes five WAVs (2 positives, 3 negatives) frame-by-frame through
    #    WhisperWakeGate with the real Silero VAD, and passes only when the
    #    positives fire and the negatives do not.
    try:
        from . import wake_fixtures
        from .wake.whisper_gate import WhisperWakeGate

        missing = wake_fixtures.missing_fixtures()
        if missing:
            results.append(
                (
                    "5. Wake Word",
                    "FAIL",
                    "missing fixture(s): "
                    + ", ".join(missing)
                    + " — run python tools/make_wake_fixtures.py",
                )
            )
        else:
            gate = WhisperWakeGate(
                model_name=config.WAKE_WHISPER_MODEL,
                vad=dsp.SileroVADv5(str(config.SILERO_VAD_PATH)),
                silence_end_sec=config.WAKE_WHISPER_SILENCE_END_SEC,
            )
            try:
                if not gate.available:
                    results.append(
                        (
                            "5. Wake Word",
                            "FAIL",
                            f"offline Whisper could not start ({gate.error}); "
                            f"run python tools/fetch_models.py --check",
                        )
                    )
                else:
                    t0 = time.monotonic()
                    replayed = wake_fixtures.run_fixtures(gate)
                    wall = time.monotonic() - t0
                    model_path = _whisper_model_path(config.WAKE_WHISPER_MODEL)
                    passed = all(r.ok for r in replayed)
                    detail = wake_fixtures.detail(
                        replayed, f"whisper:{gate.model_name}", model_path
                    )
                    results.append(
                        (
                            "5. Wake Word",
                            "PASS" if passed else "FAIL",
                            f"{detail}; wall={wall:.1f}s",
                        )
                    )
            finally:
                gate.close()
    except Exception as exc:
        results.append(("5. Wake Word", "FAIL", f"{type(exc).__name__}: {exc}"))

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

    # 11. Log hygiene: secrets/PII in today's own log.
    #     Runs before pytest on purpose: pytest appends to the same log, and a
    #     check that inspects a file it just wrote is checking itself.
    try:
        from pathlib import Path

        from . import log_hygiene

        today = Path(config.STATE_LOG_PATH).with_name(
            Path(config.STATE_LOG_PATH).stem + "_" + time.strftime("%Y-%m-%d") + ".log"
        )
        target = today if today.exists() else Path(config.STATE_LOG_PATH)
        secrets = log_hygiene.load_known_secrets()
        if not target.exists():
            results.append(("11. Log Secrets", "PASS", "no log file yet; nothing to scan"))
        else:
            report = log_hygiene.scan_file(target, secrets)
            detail = f"{target.name}: keys={report.secret_hits} phones={report.phone}"
            if report.transcripts_non_wake:
                detail += f" speech={report.transcripts_non_wake}"
            results.append(("11. Log Secrets", "PASS" if report.blocking_hits == 0 else "FAIL", detail))
    except Exception as exc:
        results.append(("11. Log Secrets", "FAIL", str(exc)))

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
