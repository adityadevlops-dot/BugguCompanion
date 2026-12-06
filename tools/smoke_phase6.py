"""Phase 6 live-ish smoke test: modules import and the Meet join path degrades cleanly.

No WhatsApp / Spotify / Brave-Meet window exists on this machine, so this proves
the *failure* paths are clean (a message, not a traceback) — it cannot prove a
real click happens.  That limitation is recorded in docs/PHASE_6_REPORT.md.

    .\\venv\\Scripts\\python.exe tools\\smoke_phase6.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from buggu import browser_ctrl, screen_reader, spotify_api, uia_match, whatsapp_ctrl


def main() -> int:
    failures: list[str] = []

    print("1) imports")
    for name, mod in (
        ("uia_match", uia_match),
        ("whatsapp_ctrl", whatsapp_ctrl),
        ("browser_ctrl", browser_ctrl),
        ("spotify_api", spotify_api),
        ("screen_reader", screen_reader),
    ):
        print(f"   {name:<14} ok ({len(dir(mod))} symbols)")

    # A control vocabulary must not contain both a target and its own negative.
    print("\n2) vocabulary self-consistency")
    checks = {
        "voice targets vs negatives": (whatsapp_ctrl._VOICE_CALL_TARGETS, whatsapp_ctrl._VOICE_CALL_NEGATIVES),
        "video targets vs negatives": (whatsapp_ctrl._VIDEO_CALL_TARGETS, whatsapp_ctrl._VIDEO_CALL_NEGATIVES),
        "accept targets vs negatives": (whatsapp_ctrl._ACCEPT_CALL_TARGETS, whatsapp_ctrl._ACCEPT_CALL_NEGATIVES),
        "send targets vs negatives": (whatsapp_ctrl._SEND_TARGETS, whatsapp_ctrl._SEND_NEGATIVES),
    }
    for label, (targets, negatives) in checks.items():
        clash = [
            t for t in targets
            if any(uia_match.normalize(n) == uia_match.normalize(t) for n in negatives)
        ]
        status = "ok" if not clash else "CLASH"
        print(f"   {label:<30} {status} {clash}")
        if clash:
            failures.append(f"{label} contains {clash} as both target and negative")

    # Every target must be reachable: a control named exactly as a target must win.
    print("\n3) every target is reachable")
    for label, (targets, negatives) in checks.items():
        for t in targets:
            score = uia_match.score_candidate(t, "", targets, negatives)[0]
            if score < uia_match.MATCH_THRESHOLD:
                failures.append(f"{label}: exact control {t!r} scores {score:.2f}")
        print(f"   {label:<30} {len(targets)} targets reachable")

    # A meeting-join attempt with no pre-join screen must return a helpful message.
    print("\n4) screen_reader degrades with no matching control")
    match, diag = screen_reader.click_matching_text(("definitely-not-on-this-screen-xyz",))
    print(f"   match={match!r}")
    print(f"   diag={diag[:120]!r}")
    if match is not None:
        failures.append("clicked something for a control that does not exist")

    print("\n5) meet join targets/negatives are disjoint")
    targets, negatives = browser_ctrl._meet_join_targets()
    clash = [t for t in targets if any(uia_match.normalize(n) == uia_match.normalize(t) for n in negatives)]
    print(f"   targets={targets}")
    print(f"   clash={clash}")
    if clash:
        failures.append(f"meet targets/negatives clash: {clash}")

    print(f"\nfailures: {len(failures)}")
    for f in failures:
        print(f"  - {f}")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
