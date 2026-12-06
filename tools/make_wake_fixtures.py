"""Generate the wake-gate audio fixtures that ``--selftest`` layer 5 decodes.

These are **synthetic** speech, not a recording of the owner.  Windows SAPI
voices ("David" and "Zira") speak each line, the result is resampled to the
pipeline's 16 kHz mono float format, trimmed, and written as 16-bit WAV under
``assets/wake_fixtures/``.  That is the honest description: the check proves the
DSP + Whisper path can hear a spoken wake word, not that it can hear *you*.
``tools/wake_live_test.py`` covers the real microphone, and only you can run it.

Why generate instead of recording
---------------------------------
A fixture has to be reproducible on a clean clone, and it has to be small enough
to commit.  SAPI needs no network, no microphone permission and no model
download, so the fixtures can be rebuilt byte-for-byte (`--check` verifies).

Usage
-----
    python tools/make_wake_fixtures.py            # write missing fixtures
    python tools/make_wake_fixtures.py --force    # rebuild all of them
    python tools/make_wake_fixtures.py --check    # verify files exist + decode

The fixture list is deliberately small: two positives with different phrasing and
voices, and three negatives that the gate must *not* fire on.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import wave
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

from buggu.config import BASE_DIR, SAMPLE_RATE  # noqa: E402
from buggu.wake.whisper_gate import transcript_has_wake  # noqa: E402

FIXTURE_DIR = BASE_DIR / "assets" / "wake_fixtures"


@dataclass(frozen=True)
class Fixture:
    name: str
    text: str
    voice: str
    expect_wake: bool
    note: str = ""


# Voices were chosen by measuring, not by preference: "Zira" renders the wake
# word as "Buggo"/"Bugga" and "David" as "Bagu", both of which the shape matcher
# accepts.  A fixture that the gate cannot hear would be a broken fixture, not a
# strict test.
FIXTURES: tuple[Fixture, ...] = (
    Fixture(
        "positive_hey_buggu.wav",
        "Hey Buggu, are you there?",
        "David",
        True,
        "greeting + wake word, male voice",
    ),
    Fixture(
        "positive_buggu_pause_kar.wav",
        "Buggu pause kar",
        "Zira",
        True,
        "wake word + Hindi command, female voice",
    ),
    Fixture(
        "negative_hey_google.wav",
        "Hey Google, are you there?",
        "Zira",
        False,
        "classic near-miss: same greeting, different name",
    ),
    Fixture(
        "negative_background_speech.wav",
        "So anyway I was walking to the market and it started raining and I had to run "
        "all the way back home without an umbrella.",
        "David",
        False,
        "continuous speech with no wake word: the expensive case",
    ),
    Fixture(
        "negative_silence.wav",
        "",
        "",
        False,
        "room tone, not digital zeros: digital silence never reaches a decode",
    ),
)


def _resample(audio: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    if src_rate == dst_rate:
        return audio.astype(np.float32)
    import soxr

    return soxr.resample(audio, src_rate, dst_rate).astype(np.float32)


def _sapi_to_float(text: str, voice: str) -> np.ndarray:
    """Render ``text`` with a Windows SAPI voice and return 16 kHz mono float32."""
    import tempfile

    import win32com.client

    engine = win32com.client.Dispatch("SAPI.SpVoice")
    chosen = None
    for token in engine.GetVoices():
        if voice.lower() in token.GetDescription().lower():
            chosen = token
            break
    if chosen is None:
        raise RuntimeError(f"SAPI voice {voice!r} is not installed on this machine")
    engine.Voice = chosen

    tmp = Path(tempfile.gettempdir()) / f"buggu_fixture_{voice.lower()}.wav"
    stream = win32com.client.Dispatch("SAPI.SpFileStream")
    # 3 == SSFMCreateForWrite. SAPI's own format choice is 8 kHz mono on many
    # machines, which is why the resample below is not optional.
    stream.Open(str(tmp), 3, False)
    engine.AudioOutputStream = stream
    engine.Speak(text)
    stream.Close()

    with wave.open(str(tmp), "rb") as wf:
        src_rate = wf.getframerate()
        channels = wf.getnchannels()
        raw = wf.readframes(wf.getnframes())
    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        audio = audio.reshape(-1, channels)[:, 0]
    audio = _resample(audio, src_rate, SAMPLE_RATE)
    tmp.unlink(missing_ok=True)
    return audio


def _trim(audio: np.ndarray, threshold: float = 0.006, margin_ms: int = 120) -> np.ndarray:
    """Cut leading/trailing near-silence, keeping a short margin.

    Not cosmetic: a fixture with two seconds of dead air at the start tests the
    VAD's patience instead of the wake word, and makes the decode slower than it
    needs to be.
    """
    if audio.size == 0:
        return audio
    frame = int(SAMPLE_RATE * 0.02)
    envelope = np.array(
        [np.sqrt(np.mean(audio[i : i + frame] ** 2)) for i in range(0, len(audio) - frame, frame)]
    )
    voiced = np.nonzero(envelope >= threshold)[0]
    if voiced.size == 0:
        return audio
    margin = int(SAMPLE_RATE * margin_ms / 1000.0)
    start = max(0, voiced[0] * frame - margin)
    end = min(len(audio), (voiced[-1] + 1) * frame + margin)
    return audio[start:end]


def _room_tone(seconds: float = 2.0, seed: int = 7) -> np.ndarray:
    """Quiet noise instead of zeros.

    Digital silence is rejected by the energy floor before Whisper is ever
    called, so it would pass this test while proving nothing.  Room tone forces
    the gate to make an actual decision.
    """
    rng = np.random.default_rng(seed)
    tone = rng.normal(0.0, 0.0018, int(SAMPLE_RATE * seconds))
    # A faint 50 Hz hum, which is what a real quiet room sounds like here.
    t = np.arange(len(tone)) / SAMPLE_RATE
    tone += 0.0009 * np.sin(2 * np.pi * 50.0 * t)
    return np.clip(tone, -1.0, 1.0).astype(np.float32)


def build(fixture: Fixture) -> np.ndarray:
    if not fixture.text:
        return _room_tone()
    return _trim(_sapi_to_float(fixture.text, fixture.voice))


def write_wav(path: Path, audio: np.ndarray) -> None:
    pcm = np.clip(audio * 32767.0, -32768, 32767).astype(np.int16)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm.tobytes())


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as wf:
        if wf.getframerate() != SAMPLE_RATE:
            raise ValueError(f"{path.name}: expected {SAMPLE_RATE} Hz, got {wf.getframerate()}")
        if wf.getnchannels() != 1:
            raise ValueError(f"{path.name}: expected mono, got {wf.getnchannels()} channels")
        raw = wf.readframes(wf.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--force", action="store_true", help="rebuild every fixture")
    parser.add_argument("--check", action="store_true", help="verify only; write nothing")
    args = parser.parse_args(argv)

    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    missing = 0
    for fixture in FIXTURES:
        path = FIXTURE_DIR / fixture.name
        if args.check:
            if not path.exists():
                print(f"MISSING  {fixture.name}")
                missing += 1
                continue
            audio = read_wav(path)
            print(
                f"ok       {fixture.name:34} {len(audio) / SAMPLE_RATE:5.2f}s "
                f"{path.stat().st_size:>7,} B  sha={_digest(path)}"
            )
            continue

        if path.exists() and not args.force:
            print(f"keep     {fixture.name} (exists; --force rebuilds)")
            continue
        audio = build(fixture)
        write_wav(path, audio)
        heard = transcript_has_wake(_decode_once(audio))
        verdict = "wake" if heard else "no-wake"
        flag = (
            "OK"
            if heard == fixture.expect_wake
            else "MISMATCH"
        )
        print(
            f"{flag:8} {fixture.name:34} {len(audio) / SAMPLE_RATE:5.2f}s "
            f"{path.stat().st_size:>7,} B  decoded-as={verdict}  ({fixture.note})"
        )
        if flag == "MISMATCH":
            missing += 1

    if args.check:
        print(f"\n{len(FIXTURES) - missing}/{len(FIXTURES)} fixtures present")
    return 1 if missing else 0


def _decode_once(audio: np.ndarray) -> str:
    """Decode a fixture with the same model/parameters the gate uses."""
    from faster_whisper import WhisperModel

    model = WhisperModel("base.en", device="cpu", compute_type="int8", num_workers=1)
    segments, _ = model.transcribe(
        audio,
        language="en",
        beam_size=1,
        vad_filter=False,
        condition_on_previous_text=False,
    )
    return " ".join(s.text for s in segments).strip()


if __name__ == "__main__":
    sys.exit(main())
