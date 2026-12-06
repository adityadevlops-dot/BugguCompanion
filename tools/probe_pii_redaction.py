"""Phase 7 probe: does `redact_pii` actually redact, and does it over-redact real logs?

Prints a pass/fail table for must-redact inputs and must-preserve inputs (because
an over-eager redactor destroys the debugging value of the log), then applies the
redactor to the last lines of the real debug log to show the effect on real data.

    .\\venv\\Scripts\\python.exe tools\\probe_pii_redaction.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from buggu.config import STATE_LOG_PATH
from buggu.secrets_mgr import redact_pii

# (input, substring that must be gone)
MUST_REMOVE = [
    ("call me on +91 9876543210", "9876543210"),
    ("my number is 9876543210", "9876543210"),
    ("email me at aditya.sharma99@gmail.com", "aditya.sharma99"),
    ("card 4111 1111 1111 1111 please", "4111 1111 1111 1111"),
    ("aadhaar 1234 5678 9012", "1234 5678 9012"),
    ("pan ABCDE1234F ok", "ABCDE1234F"),
    ("otp is 456789", "456789"),
    ("password: hunter2xyz", "hunter2xyz"),
    ("key gsk_abcdefghijklmnopqrstuv", "gsk_abcdefghijklmnopqrstuv"),
    ("gemini AIzaSyD-abcdefghijklmnopqrstuvwxyz123", "AIzaSyD-abcdefghijklmnopqrstuvwxyz123"),
]

# Must survive untouched: these are ordinary log lines.  Redacting them would
# make debugging impossible.
MUST_KEEP = [
    "Audio len=2.95s peak=0.5615 rms=0.0761",
    "turn=0999 | STT          | Transcript (deepgram): 'Hi Buggu, what is the time?'",
    "PCMAudioPlayer OutputStream opened on 'Speakers (Realtek(R) Audio)' (24kHz mono int16, provider=edge_tts)",
    "LLMRouter ready (HTTP/2 keep-alive) with providers: ['groq-fast', 'groq', 'gemini']",
    "turn=0001 | ROUTER       | Primary 'groq-fast' won",
    "BUILD 2026-12-05T13:55:19Z seq=000123",
    "PLAYBACK_VERIFIED title='Kesariya' artist='Arijit Singh' score=91.4",
    "PHONE_ALERT conf=0.157 bbox=(82, 33, 295, 258)",
]


def main() -> int:
    failures = 0

    print("MUST REMOVE")
    print(f"{'input':<52} {'result'}")
    print("-" * 100)
    for src, secret in MUST_REMOVE:
        got = redact_pii(src)
        ok = secret not in got
        failures += 0 if ok else 1
        print(f"{'ok  ' if ok else 'FAIL'} {src[:48]:<48} -> {got[:50]}")

    print("\nMUST KEEP (no over-redaction)")
    print("-" * 100)
    for src in MUST_KEEP:
        got = redact_pii(src)
        ok = got == src
        failures += 0 if ok else 1
        print(f"{'ok  ' if ok else 'FAIL'} {src[:70]}")
        if not ok:
            print(f"        became: {got[:70]}")

    print(f"\nreal debug log: {STATE_LOG_PATH}")
    if STATE_LOG_PATH.exists():
        lines = STATE_LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()[-6:]
        print("\nbefore -> after (only changed lines shown):")
        changed = 0
        for ln in lines:
            red = redact_pii(ln)
            if red != ln:
                changed += 1
                print(f"  IN : {ln[:100]}")
                print(f"  OUT: {red[:100]}")
        print(f"  {changed}/{len(lines)} tail lines would change")
    else:
        print("  (no log file yet)")

    print(f"\nfailures: {failures}")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
