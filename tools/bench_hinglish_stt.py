"""Phase 4: can we improve Hinglish accuracy on the live path?

The handoff asks for "Hinglish Roman/Devanagari mixed utterances ke liye STT
prompt/post-processing refine karo".  Rather than adding a clever post-processor
on faith, measure the levers that actually exist:

1. Groq Whisper ``prompt`` (the existing hint) vs a Hinglish-friendlier prompt.
2. Groq Whisper ``language="en"`` (current) vs ``language=None`` (auto-detect).
3. Deepgram language ``multi`` vs ``hi`` vs ``en``.

Reference strings are what was spoken; scoring is normalised token F1 so a single
spelling variant does not dominate.

    .\\venv\\Scripts\\python.exe tools\\bench_hinglish_stt.py
"""

from __future__ import annotations

import io
import sys
import tempfile
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np

from buggu import config, memory, stt

SPOKEN = [
    ("Kesariya gaana chala do YouTube par", "kaariya gaana chala do youtube par"),
    ("mera exam kal subah hai yaad rakho", "mera exam kal subah hai yaad rakho"),
    ("wifi kitna slow kyu chal raha hai", "wifi kitna slow kyu chal raha hai"),
    ("Buggu laptop thoda slow ho gaya hai check karo", "buggu laptop thoda slow ho gaya hai check karo"),
]

PROMPTS = {
    "none": None,
    "current": "Buggu, Hey Buggu, YouTube, Brave, WhatsApp, Spotify, Antigravity, VS Code.",
    "hinglish": (
        "Buggu is a Hinglish voice assistant. The user mixes Roman Hindi and "
        "English: gaana chala do, yaad rakho, thoda slow hai, exam kal hai, "
        "wifi check karo. Transcribe in Roman script exactly as spoken."
    ),
}


def _speak(text: str) -> np.ndarray:
    import win32com.client

    tmp = Path(tempfile.mkdtemp(prefix="buggu_hing_")) / "p.wav"
    op = win32com.client.Dispatch("SAPI.SpFileStream")
    op.Open(str(tmp), 3, False)
    v = win32com.client.Dispatch("SAPI.SpVoice")
    v.AudioOutputStream = op
    v.Speak(text)
    op.Close()
    with wave.open(str(tmp), "rb") as wf:
        pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32767.0
        rate = wf.getframerate()
    if rate != config.SAMPLE_RATE:
        n = int(round(len(pcm) * config.SAMPLE_RATE / rate))
        pcm = np.interp(np.linspace(0, len(pcm) - 1, n), np.arange(len(pcm)), pcm).astype(np.float32)
    return pcm


def _tokens(s: str) -> list[str]:
    return [t for t in "".join(c.lower() if c.isalnum() or c.isspace() else " " for c in s).split() if t]


def f1(ref: str, hyp: str) -> float:
    """Token F1 — tolerant of one spelling variant, sensitive to missing words."""
    r, h = _tokens(ref), _tokens(hyp)
    if not r or not h:
        return 0.0
    from collections import Counter

    common = Counter(r) & Counter(h)
    overlap = sum(common.values())
    if overlap == 0:
        return 0.0
    precision = overlap / len(h)
    recall = overlap / len(r)
    return 2 * precision * recall / (precision + recall)


def _groq_once(audio: np.ndarray, prompt: str | None, language: str | None) -> str:
    router = stt._STT_ROUTER
    client = router.clients.get("groq-turbo")
    if client is None:
        return ""
    model = next(p["model"] for p in router.providers if p["name"] == "groq-turbo")
    buf = io.BytesIO(stt.pcm_to_wav(audio))
    buf.name = "u.wav"
    kwargs: dict = {"file": buf, "model": model, "response_format": "verbose_json", "temperature": 0.0}
    if prompt:
        kwargs["prompt"] = prompt
    if language:
        kwargs["language"] = language
    resp = client.audio.transcriptions.create(**kwargs)
    return (getattr(resp, "text", "") or "").strip()


def _deepgram_once(audio: np.ndarray, language: str) -> str:
    router = stt._STT_ROUTER
    dg = next(p for p in router.providers if p.get("type") == "deepgram")
    params = [("model", dg.get("model", "nova-3")), ("language", language), ("smart_format", "true")]
    for term in stt._get_keyterms():
        params.append(("keyterm", term))
    import os

    resp = router._dg_http.post(
        dg["base_url"],
        params=params,
        headers={"Authorization": f"Token {os.getenv(dg['api_key_env'], '')}", "Content-Type": "audio/wav"},
        content=stt.pcm_to_wav(audio),
    )
    resp.raise_for_status()
    alt = resp.json()["results"]["channels"][0]["alternatives"][0]
    return (alt.get("transcript") or "").strip()


def main() -> int:
    if not (config.GROQ_API_KEY and config.DEEPGRAM_API_KEY):
        print("Need GROQ_API_KEY and DEEPGRAM_API_KEY")
        return 2

    samples = [(spoken, ref, _speak(spoken)) for spoken, ref in SPOKEN]
    print(f"{len(samples)} spoken samples\n")

    results: list[tuple[str, float]] = []

    for label, prompt in PROMPTS.items():
        scores = [f1(ref, _groq_once(a, prompt, "en")) for _s, ref, a in samples]
        results.append((f"groq prompt={label} lang=en", sum(scores) / len(scores)))

    scores = [f1(ref, _groq_once(a, PROMPTS["hinglish"], None)) for _s, ref, a in samples]
    results.append(("groq prompt=hinglish lang=auto", sum(scores) / len(scores)))

    for lang in ("multi", "hi", "en"):
        scores = [f1(ref, _deepgram_once(a, lang)) for _s, ref, a in samples]
        results.append((f"deepgram lang={lang}", sum(scores) / len(scores)))

    print(f"{'configuration':<34} {'mean token F1':>14}")
    print("-" * 50)
    for label, score in sorted(results, key=lambda x: -x[1]):
        print(f"{label:<34} {score:>13.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
