"""Phase 6 probe: does the focus guard refuse to act on a non-matching window?

The safety property that matters is *not* "the guard can focus a window" (it can,
that is ordinary behaviour).  It is:

    when the foreground window is not the requested AUMID, no click/keystroke
    is produced and the caller is told it failed.

Everything here is read-only against the real desktop.  No window is focused,
no click or key is sent: the decoy AUMIDs simply do not exist, so
``ensure_foreground_aumid`` must return False before any input is generated.

    .\\venv\\Scripts\\python.exe tools\\probe_focus_guard.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import win32gui

from buggu import focus_guard, pwa_identity

# AUMIDs that must never resolve to a window on this machine.
DECOYS = (
    "spotify:SongPop",
    "not-a-real-aumid-at-all",
    "",
)


def main() -> int:
    fg = win32gui.GetForegroundWindow()
    fg_title = win32gui.GetWindowText(fg)
    fg_aumid = pwa_identity._get_window_aumid(fg)
    windows = pwa_identity.list_windows()

    print(f"foreground hwnd={fg} aumid={fg_aumid[:60]!r} title={fg_title[:50]!r}")
    print(f"{len(windows)} PWA windows visible\n")

    failures: list[str] = []

    # 1. is_foreground_aumid must agree with the raw attribute for the real window.
    if fg_aumid:
        got = pwa_identity.is_foreground_aumid(fg_aumid)
        print(f"1) is_foreground_aumid(actual foreground {fg_aumid[:40]!r}) = {got}")
        if not got:
            failures.append("real foreground AUMID not recognised as foreground")

    # 2. A different real AUMID must not be reported as foreground.
    others = [w["aumid"] for w in windows if w["aumid"] and w["aumid"] != fg_aumid]
    if others:
        other = others[0]
        got = pwa_identity.is_foreground_aumid(other)
        print(f"2) is_foreground_aumid(other real {other[:40]!r}) = {got}  (must be False)")
        if got:
            failures.append(f"background AUMID {other!r} falsely reported as foreground")

    # 3. Non-existent AUMIDs must be refused, and the refusal must be the
    #    guard's own decision rather than luck (no window can be found).
    print("\n3) refusal check (must all be refused, and complete in < timeout):")
    for decoy in DECOYS:
        import time

        t0 = time.perf_counter()
        ok, msg = focus_guard.ensure_foreground_aumid(decoy)
        dt = (time.perf_counter() - t0) * 1000
        refused = not ok
        print(f"   {decoy!r:<30} -> ok={ok} ({dt:5.0f} ms) msg={msg!r} {'REFUSED' if refused else 'ALLOWED'}")
        if not refused:
            failures.append(f"decoy AUMID {decoy!r} was allowed")

    # 4. The input-sending wrappers must abort on a decoy, proving the guard is
    #    actually in the path and not just advisory.  Coordinates are off-screen
    #    so that even a bug could not click a real control.
    print("\n4) guarded actions on a decoy AUMID (must all return ok=False):")
    probes = [
        ("guarded_click", lambda: focus_guard.guarded_click(-5, -5, "not-a-real-aumid-at-all")),
        ("guarded_press", lambda: focus_guard.guarded_press("f24", "not-a-real-aumid-at-all")),
    ]
    for name, call in probes:
        ok, msg = call()
        print(f"   {name:<14} -> ok={ok} msg={msg!r}")
        if ok:
            failures.append(f"{name} proceeded despite a non-matching AUMID")

    # 5. Empty AUMID footgun: is_foreground_aumid('') must not be True merely
    #    because the foreground window happens to have no AUMID.
    empty_got = pwa_identity.is_foreground_aumid("")
    print(f"\n5) is_foreground_aumid('') = {empty_got} (foreground raw aumid={fg_aumid[:40]!r})")
    if empty_got:
        # Report, not fail: ensure_foreground_aumid() guards empty input itself.
        print("   NOTE: empty string matches a window with no AUMID; public guard rejects ''.")

    print(f"\nfailures: {len(failures)}")
    for f in failures:
        print(f"  - {f}")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
