"""Scan Buggu's log directory for leaked secrets and PII, and tell you what to do.

Run this yourself. By default it only **reads** — nothing is masked, nothing is
deleted, and no matched value is ever printed. You see a count per file and a
verdict; the decision stays yours.

    python tools/scrub_logs.py                 # scan, print counts (default)
    python tools/scrub_logs.py --list          # also name the files to delete
    python tools/scrub_logs.py --rewrite       # mask secrets in place, keep a .bak
    python tools/scrub_logs.py --rewrite --list  # both

What it looks for:

1. the four-plus real secret values in Windows Credential Manager (searched by
   exact bytes, never echoed). This is the authoritative check.
2. provider key prefixes: ``gsk_``, ``AIza``, ``sk-or-``, ``csk-``, ``sk-``,
   Deepgram-style 40-hex values, JWTs, and ``api_key=``/``Bearer`` context.
3. phone numbers, by the same rule ``redact_pii`` uses.
4. transcript lines. ``Transcript (provider): '…'`` is the user's actual speech;
   only lines containing the wake word are considered benign.

Exit code is 1 when a file contains key material or a phone number, so this can
gate a release. ``--rewrite`` writes a ``.bak`` beside each file it changes and
refuses to write a file that still scans dirty.

Rotation matters: ``buggu_debug.log`` rolls at 1 MB, so a key leaked an hour ago
may only exist in ``buggu_debug.log.1``. Every file in the directory is scanned.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from buggu import config, log_hygiene  # noqa: E402


def _fmt(counts: dict[str, int]) -> str:
    return ", ".join(f"{name}={n}" for name, n in sorted(counts.items()))


def _verdict(report: log_hygiene.FileReport) -> str:
    if report.secret_hits:
        return "SECRET"
    if report.phone:
        return "PHONE"
    if report.transcripts_non_wake:
        return "SPEECH"
    return "clean"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Scan Buggu logs for secrets and PII. Read-only by default.",
        epilog="Nothing is deleted by this tool. Masking requires --rewrite.",
    )
    parser.add_argument(
        "--rewrite",
        action="store_true",
        help="mask secrets and non-wake speech in place (writes a .bak first)",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="name the files that should be deleted; delete nothing",
    )
    parser.add_argument(
        "--dir",
        type=Path,
        default=None,
        help=f"log directory (default: {config.LOGS_DIR})",
    )
    parser.add_argument(
        "--no-metrics",
        action="store_true",
        help="only scan buggu_debug.log* (skip metrics_*.json)",
    )
    args = parser.parse_args(argv)

    log_dir = (args.dir or config.LOGS_DIR).resolve()
    if not log_dir.is_dir():
        print(f"No log directory at {log_dir}. Nothing to scan.", file=sys.stderr)
        return 0

    secrets = log_hygiene.load_known_secrets()
    files = log_hygiene.log_files(log_dir, include_metrics=not args.no_metrics)

    print(f"Log directory : {log_dir}")
    print(f"Secret values : {len(secrets)} resolved from Credential Manager (values never printed)")
    print(f"Files         : {len(files)}")
    print("")
    header = f"{'file':<32} {'size':>9}  {'verdict':<8}  detail"
    print(header)
    print("-" * len(header))

    reports: list[log_hygiene.FileReport] = []
    for path in files:
        report = log_hygiene.scan_file(path, secrets)
        reports.append(report)
        bits: list[str] = []
        if report.exact:
            bits.append("credential: " + _fmt(report.exact))
        if report.prefix:
            bits.append("prefix: " + _fmt(report.prefix))
        if report.phone:
            bits.append(f"phone={report.phone}")
        if report.transcripts_non_wake:
            bits.append(f"non-wake-speech={report.transcripts_non_wake}")
        if path.name.endswith(".bak"):
            bits.append("backup: delete once the masked file looks right")
        print(
            f"{path.name:<32} {report.bytes:>9,}  {_verdict(report):<8}  "
            + ("; ".join(bits) if bits else "-")
        )

    dirty = [r for r in reports if r.has_sensitive]
    speech_only = [r for r in reports if not r.has_sensitive and r.transcripts_non_wake]

    print("")
    print(f"files with key material or phone numbers: {len(dirty)}")
    print(f"files with non-wake speech only        : {len(speech_only)}")

    if args.list:
        print("")
        print("Delete these (they contain key material or phone numbers):")
        if not dirty:
            print("  (none)")
        for r in dirty:
            print(f"  {r.path}")
        if speech_only:
            print("")
            print("These contain ordinary conversation but no key material.")
            print("Deleting them is the privacy-correct choice, not an emergency:")
            for r in speech_only:
                print(f"  {r.path}")

    if args.rewrite:
        print("")
        print("Masking in place (a .bak is written beside each changed file):")
        for r in reports:
            if not r.total_hits:
                continue
            changed, after = log_hygiene.rewrite_file(r.path, secrets)
            if changed:
                print(f"  MASKED  {r.path.name}  -> {_verdict(after)}")
                print(
                    f"          backup kept at {r.path.name}.bak — it still contains the "
                    f"original bytes. Delete it once you are satisfied.",
                )
            elif after.blocking_hits:
                print(
                    f"  SKIP    {r.path.name}: still dirty after masking "
                    f"({_fmt(after.exact) or _fmt(after.prefix)}). "
                    f"Delete it instead.",
                    file=sys.stderr,
                )
            else:
                print(f"  clean   {r.path.name}")

    print("")
    if dirty:
        print("ACTION: rotate the affected keys. See docs/SECRETS_NOTES.md.")
        if not args.rewrite and not args.list:
            print("        --list names the files, --rewrite masks them in place.")
        return 1

    print("No key material or phone numbers found in the scanned logs.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
