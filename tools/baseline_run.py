"""Phase 0 baseline run — HUMAN script.

Why: before any fix, measure how much microphone audio Buggu sends to a cloud
STT provider while a video plays on the laptop speakers.  This script does not
change behaviour; it drives the real app and reports the numbers.

What it does
    1. Starts ``main.py`` (the real GUI + orchestrator) as a child process.
    2. Every ``--sample-sec`` seconds it reads ``logs/metrics_latest.json``
       (written by the app's own 60 s exporter) and remembers the values.
    3. After ``--minutes`` it stops the app and writes the table.

What YOU must do
    * Close anything that uses the mic (Teams, OBS, other Buggu instances).
    * Start the YouTube/video content on the laptop speakers at your normal
      volume — the kind you actually watch while working.
    * Say "Hey Buggu" / "Buggu" a few times during the run, and give 3-5 real
      commands (e.g. "Buggu, pause kar").  Write down how many you tried and how
      many worked; the script cannot know which replies were correct.
    * Keep the video playing for the whole run.

Run it (from the project root, in a normal PowerShell window):

    .\\venv\\Scripts\\python.exe tools\\baseline_run.py --minutes 20

Safe defaults: 20 minutes, 15 s sampling, writes ``docs/BASELINE.md``.
Nothing is uploaded by this script; the app only sends audio that its own gates
allow, which is exactly what we are measuring.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Windows consoles default to cp1252; Buggu's report text contains Devanagari and
# the '≈' sign, so force UTF-8 on stdout/stderr instead of degrading the text.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

SNAPSHOT_PATH = ROOT / "logs" / "metrics_latest.json"
DEBUG_LOG = ROOT / "logs" / "buggu_debug.log"
OUT_DEFAULT = ROOT / "docs" / "BASELINE.md"


def _read_snapshot() -> Optional[dict[str, Any]]:
    try:
        if not SNAPSHOT_PATH.exists():
            return None
        return json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
    except Exception:
        return None


def _green(text: str) -> str:
    return f"\033[92m{text}\033[0m" if os.name == "nt" and sys.stdout.isatty() else text


def _count_recent_log_lines(pattern: str, since_ts: float) -> int:
    """Count matching lines in the debug log written after ``since_ts`` (best effort)."""
    if not DEBUG_LOG.exists():
        return 0
    count = 0
    try:
        with DEBUG_LOG.open("r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                if pattern in line and _line_is_recent(line, since_ts):
                    count += 1
    except Exception:
        return count
    return count


def _line_is_recent(line: str, since_ts: float) -> bool:
    # Log prefix is HH:MM:SS; compare only within the same day (baseline runs are short).
    try:
        stamp = line.split("|", 1)[0].strip()
        hh, mm, ss = (int(x) for x in stamp.split(":"))
        now = time.localtime()
        then = time.mktime((now.tm_year, now.tm_mon, now.tm_mday, hh, mm, ss, 0, 0, -1))
        return then >= since_ts - 1
    except Exception:
        return False


def _fmt_causes(causes: dict[str, float]) -> str:
    if not causes:
        return "0.0 s (no cloud audio)"
    parts = [f"{name}={value:.1f}s" for name, value in sorted(causes.items())]
    return ", ".join(parts)


def build_report(
    *,
    started_at: datetime,
    minutes: float,
    samples: list[dict[str, Any]],
    commands_tried: int,
    commands_ok: int,
    notes: str,
) -> str:
    first = samples[0] if samples else {}
    last = samples[-1] if samples else {}

    def delta(key: str) -> dict[str, float]:
        a = (first.get(key) or {})
        b = (last.get(key) or {})
        return {k: round(float(b.get(k, 0)) - float(a.get(k, 0)), 1) for k in set(a) | set(b)}

    cloud_1h = last.get("cloud_audio_seconds_1h", {}) or {}
    cloud_delta = delta("cloud_audio_seconds_1h")
    wake_delta = round(float(last.get("wake_events_1h", 0)) - float(first.get("wake_events_1h", 0)), 0)
    rejected = last.get("wake_rejected_by_1h", {}) or {}
    blocked = last.get("precloud_blocked_seconds_1h", {}) or {}
    dropped = last.get("stt_dropped_by_1h", {}) or {}
    errors = last.get("stt_provider_errors_1h", {}) or {}
    tool_miss = round(float(last.get("tool_miss_1h", 0)) - float(first.get("tool_miss_1h", 0)), 0)

    total_cloud = sum(cloud_1h.values())
    per_hour = (total_cloud / minutes * 60.0) if minutes > 0 else 0.0
    success = (commands_ok / commands_tried * 100.0) if commands_tried else float("nan")

    lines: list[str] = []
    lines.append("# Baseline — Phase 0 (media playing on speakers)")
    lines.append("")
    lines.append(f"- Started: {started_at.isoformat(timespec='seconds')}")
    lines.append(f"- Duration: {minutes:.0f} min ({len(samples)} samples)")
    lines.append("- Scenario: speech-heavy video playing on the laptop speakers throughout, "
                 "with a few real \"Hey Buggu\" attempts and commands.")
    lines.append("- Source of numbers: `logs/metrics_latest.json` (60 s exporter), last snapshot.")
    lines.append("")
    lines.append("## The one number that matters")
    lines.append("")
    lines.append(f"**Cloud audio while the video was playing: {total_cloud:.1f} s in {minutes:.0f} min "
                 f"≈ {per_hour:.0f} s/hour.**")
    lines.append("")
    wake_total = float(last.get("wake_events_1h", 0) or 0)
    if wake_total <= 0:
        lines.append("> **WARNING — this run had ZERO wake events.**")
        lines.append("> Buggu cannot hear \"Hey Buggu\" without a Picovoice AccessKey plus")
        lines.append("> `data/models/hey_buggu_windows.ppn`. Any command attempts therefore")
        lines.append("> never reached the cloud; they were discarded locally in IDLE.")
        lines.append("> Treat the command-success column as **not measured**, and fix the")
        lines.append("> wake prerequisite (H1) before calling these numbers the baseline.")
        lines.append("")
    lines.append("Target after all phases: **0 s** in IDLE/SLEEPING. This run is the 'before' picture.")
    lines.append("")
    lines.append("## Cloud audio by cause")
    lines.append("")
    lines.append("| Cause | Seconds (1 h window, final) | Change during run |")
    lines.append("|---|---|---|")
    for cause in ("wake_triggered", "followup", "idle_vad", "sleep_vad", "other"):
        lines.append(f"| {cause} | {cloud_1h.get(cause, 0.0):.1f} | {cloud_delta.get(cause, 0.0):+.1f} |")
    lines.append("")
    lines.append("## Gates and drops")
    lines.append("")
    lines.append(f"- Wake events: **{wake_delta:.0f}**")
    lines.append(f"- Wake rejected by: {json.dumps(rejected) if rejected else '{}'}")
    lines.append(f"- Audio blocked locally (not uploaded): {_fmt_causes(blocked)}")
    lines.append(f"- Transcripts dropped after STT: {json.dumps(dropped) if dropped else '{}'}")
    lines.append(f"- STT provider errors: {json.dumps(errors) if errors else '{}'}")
    lines.append(f"- Tool misses (action asked, prose answered): **{tool_miss:.0f}**")
    lines.append("")
    lines.append("## Command success (typed in by you)")
    lines.append("")
    if commands_tried:
        lines.append(f"- Tried: {commands_tried}, worked: {commands_ok} → **{success:.1f}%**")
    else:
        lines.append("- Not measured (no command count supplied).")
    lines.append("")
    lines.append("## Reference: the 2200 s/hour symptom")
    lines.append("")
    lines.append(f"This run: **{per_hour:.0f} s/hour**. Your old logs showed ~2200 s/hour with media "
                 "playing, which is the bug Phase 1/2 fix.")
    lines.append("")
    if notes.strip():
        lines.append("## Your notes")
        lines.append("")
        lines.append(notes.strip())
        lines.append("")
    lines.append("## What Phase 0 already proves")
    lines.append("")
    lines.append("- Every second of cloud audio is now attributed to a cause (the table above).")
    lines.append("- `idle_vad` / `sleep_vad` > 0 is exactly the leak Phase 1 must drive to zero.")
    lines.append(f"- Metrics generated at: {last.get('generated_at', 'n/a')} "
                 f"(snapshot age {last.get('snapshot_age_sec', '?')} s)")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="Buggu Phase 0 baseline run (HUMAN)")
    ap.add_argument("--minutes", type=float, default=20.0, help="run length (default 20)")
    ap.add_argument("--sample-sec", type=float, default=15.0, help="snapshot poll interval")
    ap.add_argument("--out", type=Path, default=OUT_DEFAULT, help="report path")
    ap.add_argument("--commands-tried", type=int, default=0)
    ap.add_argument("--commands-ok", type=int, default=0)
    ap.add_argument("--notes", default="")
    ap.add_argument("--no-launch", action="store_true", help="measure an already-running Buggu")
    args = ap.parse_args()

    print("=" * 74)
    print(" Buggu Phase 0 — baseline with media playing")
    print("=" * 74)
    print(f" Duration        : {args.minutes:.0f} min")
    print(f" Snapshot file   : {SNAPSHOT_PATH}")
    print(f" Report          : {args.out}")
    if not args.no_launch:
        print("\n BEFORE STARTING: play your speech-heavy YouTube video on the speakers now.")
        print(" During the run: say \"Hey Buggu\" a few times and give 3-5 real commands,")
        print(" then tell the script how many worked (or edit the report afterwards).")
        try:
            input("\n Press Enter when the video is playing and you are ready... ")
        except (EOFError, KeyboardInterrupt):
            print("\n (no interactive console; starting immediately)")

    started_at = datetime.now()
    started_ts = time.time()
    samples: list[dict[str, Any]] = []

    proc: Optional[subprocess.Popen] = None
    if not args.no_launch:
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "main.py")],
            cwd=str(ROOT),
            env=env,
        )
        print(f" Started Buggu (pid {proc.pid}). Watching metrics...")

    deadline = time.monotonic() + args.minutes * 60.0
    try:
        while time.monotonic() < deadline:
            snap = _read_snapshot()
            if snap is not None:
                samples.append(snap)
                total = sum((snap.get("cloud_audio_seconds_1h") or {}).values())
                remaining = int(deadline - time.monotonic())
                print(
                    f" [{remaining:4d}s left] cloud_1h={total:6.1f}s  "
                    f"by_cause={json.dumps(snap.get('cloud_audio_seconds_1h') or {}, separators=(',', ':'))}  "
                    f"wake={snap.get('wake_events_1h', 0):.0f}"
                )
            else:
                print(" [waiting] no metrics snapshot yet (the app writes one every 60 s)")
            time.sleep(args.sample_sec)
    except KeyboardInterrupt:
        print("\n Interrupted — writing a partial report.")
    finally:
        if proc is not None and proc.poll() is None:
            print(" Stopping Buggu...")
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()

    if not samples:
        print("No metrics snapshot was ever produced. Is Buggu starting correctly? "
              f"Check {DEBUG_LOG}")
        return 1

    report = build_report(
        started_at=started_at,
        minutes=args.minutes,
        samples=samples,
        commands_tried=args.commands_tried,
        commands_ok=args.commands_ok,
        notes=args.notes,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report, encoding="utf-8")

    last = samples[-1]
    total = sum((last.get("cloud_audio_seconds_1h") or {}).values())
    print("\n" + "=" * 74)
    print(f" RESULT: {total:.1f} s of cloud audio in the last hour window "
          f"≈ {total / args.minutes * 60.0:.0f} s/hour")
    print(f" Report written to {args.out}")
    print("=" * 74)
    print(_green("Next: paste docs/BASELINE.md back to the agent."))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
