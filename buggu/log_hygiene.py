"""Log hygiene: find (and optionally mask) secrets and PII in Buggu's own logs.

This is the module behind ``tools/scrub_logs.py`` and self-test layer 11. It is
deliberately separate from ``secrets_mgr.redact_pii`` because the two jobs are
different:

* ``redact_pii`` runs *before* a line is written. It must be fast, conservative,
  and never damage an ordinary log line.
* this module runs *after the fact*, over files that already exist. It can
  afford to be suspicious, and it must never print a match. It reports counts
  per file so a human can decide what to delete.

Detection is two-layered on purpose, and the order matters:

1. **Exact values from the credential store.** This is authoritative: if the
   real ``GROQ_API_KEY`` appears in a log, it is found no matter what shape the
   key has. This is the only layer that catches a key whose prefix we do not
   know (Deepgram, a rotated key stored by a newer provider, a token pasted into
   a message).
2. **Provider key prefixes.** A backstop for values that are no longer in the
   store — a rotated key, a key from another machine, a key copied out of a
   screenshot. It cannot prove a value is *your* key, only that it looks like one.

Nothing here writes, prints, or returns a secret. Callers get counts, names and
paths.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

# How much of a secret is enough to search for. Shorter values are ignored:
# searching a 4-character "secret" would match unrelated text constantly.
MIN_SECRET_LEN = 12

# Secrets worth searching for by exact value. Everything in the credential
# store, plus tokens the app keeps outside ``_SECRET_ENV_NAMES``.
EXTRA_SECRET_NAMES = (
    "BUGGU_EXT_TOKEN",
    "BUGGU_EXT_ID",
    "SPOTIFY_ACCESS_TOKEN",
    "SPOTIFY_REFRESH_TOKEN",
    "SPOTIFY_CLIENT_ID",
)

# --------------------------------------------------------------- key prefixes
# ``sk-`` is deliberately last: ``sk-or-…`` and ``sk-ant-…`` are longer, more
# specific spellings and must win. Each entry is (label, compiled pattern).
# The negative lookbehind stops "vosk-model-small-en-us" from matching ``sk-``.
PROVIDER_KEY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("groq", re.compile(r"(?<![A-Za-z0-9])gsk_[A-Za-z0-9]{20,}")),
    ("gemini", re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{30,}")),
    ("openrouter", re.compile(r"(?<![A-Za-z0-9])sk-or-[A-Za-z0-9_-]{20,}")),
    ("cerebras", re.compile(r"(?<![A-Za-z0-9])csk-[A-Za-z0-9]{20,}")),
    ("openai-style", re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}")),
    # Deepgram v1 keys are 40 lowercase hex characters. Handled separately in
    # ``_scan_text`` so hash-shaped lines can be discounted.
    # Deepgram/anything else that hands out a JWT.
    ("jwt", re.compile(r"(?<![A-Za-z0-9])eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    # Contextual: ``api_key=…``, ``Authorization: Bearer …``. Catches a key whose
    # prefix we have never seen, when the log says what it is.
    (
        "contextual",
        re.compile(
            r"(?i)\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|"
            r"client[_-]?secret|authorization|bearer)\b\s*[:=]?\s*(?!\[REDACTED)"
            r"[A-Za-z0-9_\-\.]{16,}"
        ),
    ),
)

# ---------------------------------------------------------------------- phone
# Same rule ``redact_pii`` uses, so the two agree on what a phone number is:
# Indian mobile shape, optional +91, not part of a longer digit run.
PHONE_PATTERN = re.compile(r"(?<!\d)(?:\+91[-\s]?)?[6-9]\d{9}(?!\d)")

# A 40-hex run is the shape of a Deepgram key, but it is also the shape of a git
# object id. Counting every one would bury a real finding in noise, so a hex run
# is only reported as *possibly* a key when the line does not look like a hash.
_HEX40 = re.compile(r"(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])")
_HASH_CONTEXT = re.compile(r"(?i)\b(?:hash|sha1?|sha256|commit|revision|rev|build|digest|etag)\b")

# Transcript lines the pipeline writes. Both are STT output, i.e. the user's
# actual speech, which is why they are scanned separately from key material.
_TRANSCRIPT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"Transcript \((?P<src>[A-Za-z0-9_\-]+)\):\s*(?P<text>.+)$"),
    re.compile(r"Wake gate: heard the wake word in (?P<text>.+?)\s*\(\d+\s*ms\)\."),
)

MARK_SECRET = "[REDACTED_SECRET]"
MARK_KEY = "[REDACTED_KEY]"
MARK_PHONE = "[REDACTED_PHONE]"
MARK_TRANSCRIPT = "[REDACTED_TRANSCRIPT]"


@dataclass
class FileReport:
    """Counts for one file. Never contains a matched value."""

    path: Path
    bytes: int = 0
    # secret value name -> occurrences (name only: "GROQ_API_KEY")
    exact: dict[str, int] = field(default_factory=dict)
    # prefix label -> occurrences
    prefix: dict[str, int] = field(default_factory=dict)
    phone: int = 0
    transcripts_total: int = 0
    transcripts_non_wake: int = 0

    @property
    def secret_hits(self) -> int:
        return sum(self.exact.values()) + sum(self.prefix.values())

    @property
    def blocking_hits(self) -> int:
        """Hits that must be zero before a masked file can be written.

        Ambiguous shapes are excluded: a 40-hex run may be a Deepgram key or a
        git hash, and refusing to write the file because of it would make
        ``--rewrite`` unable to finish. It is still reported, and a real
        Deepgram key *in the credential store* is masked exactly and does not
        block.
        """
        ambiguous = sum(n for label, n in self.prefix.items() if label.endswith("?"))
        return self.secret_hits - ambiguous + self.phone

    @property
    def has_sensitive(self) -> bool:
        """Anything that warrants deleting or masking the file."""
        return self.secret_hits > 0 or self.phone > 0

    @property
    def total_hits(self) -> int:
        return self.secret_hits + self.phone + self.transcripts_non_wake


# --------------------------------------------------------------------- loading
def load_known_secrets(getter=None) -> dict[str, str]:
    """Return ``{name: value}`` from the credential store, values never printed.

    ``getter`` exists so tests can inject a fake store without touching keyring.
    """
    if getter is None:
        from . import secrets_mgr

        names = tuple(secrets_mgr._SECRET_ENV_NAMES) + EXTRA_SECRET_NAMES
        getter = secrets_mgr.get_secret
    else:
        names = tuple(EXTRA_SECRET_NAMES) + ("GROQ_API_KEY", "DEEPGRAM_API_KEY", "GEMINI_API_KEY")

    found: dict[str, str] = {}
    for name in names:
        try:
            val = (getter(name) or "").strip()
        except Exception:  # noqa: BLE001 - a broken store must not stop the scan
            continue
        if len(val) >= MIN_SECRET_LEN:
            found[name] = val
    return found


# ------------------------------------------------------------------- scanning
def _scan_text(
    text: str,
    secrets: dict[str, str],
    *,
    count_transcripts: bool = True,
) -> FileReport:
    report = FileReport(path=Path("<memory>"), bytes=len(text.encode("utf-8", "ignore")))

    # Layer 1: exact values. Remove them from the text before layer 2 runs, so a
    # real key is counted once (as the key it is) instead of also being counted
    # as "some groq-shaped string". The two counters then mean different things
    # and neither inflates the other.
    residue = text
    for name, value in secrets.items():
        n = residue.count(value)
        if n:
            report.exact[name] = n
            residue = residue.replace(value, MARK_SECRET)

    # Layer 2: prefix shapes on what is left.
    for label, pattern in PROVIDER_KEY_PATTERNS:
        n = len(pattern.findall(residue))
        if n:
            report.prefix[label] = n

    # Layer 2b: 40-hex runs, minus the ones the same line labels as a hash.
    hex_like = 0
    for line in residue.splitlines():
        runs = len(_HEX40.findall(line))
        if not runs:
            continue
        if _HASH_CONTEXT.search(line):
            continue
        hex_like += runs
    if hex_like:
        report.prefix["deepgram-hex?"] = hex_like

    report.phone = len(PHONE_PATTERN.findall(residue))

    if count_transcripts:
        for line in text.splitlines():
            for pattern in _TRANSCRIPT_PATTERNS:
                m = pattern.search(line)
                if not m:
                    continue
                report.transcripts_total += 1
                if not _is_wake_transcript(m.group("text")):
                    report.transcripts_non_wake += 1
                break

    return report


def _is_wake_transcript(text: str) -> bool:
    """True when the quoted speech actually contains the wake word.

    A wake-word transcript is the string the gate is *supposed* to see; it
    carries no intent beyond "the user said Buggu". Anything else is ordinary
    conversation and should not be sitting in a log file.
    """
    try:
        from .wake.whisper_gate import transcript_has_wake

        return transcript_has_wake(text)
    except Exception:  # noqa: BLE001 - never fail a scan over a helper import
        return bool(re.search(r"(?i)bugg|bhagg|bagg", text))


def scan_text(text: str, secrets: Optional[dict[str, str]] = None) -> FileReport:
    """Scan an in-memory string. Public entry point for the self-test."""
    return _scan_text(text, secrets if secrets is not None else {})


def scan_file(path: Path, secrets: Optional[dict[str, str]] = None) -> FileReport:
    """Scan one file. Binary files are searched for secret values only."""
    path = Path(path)
    report = FileReport(path=path)
    try:
        report.bytes = path.stat().st_size
    except OSError:
        return report

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        detailed = _scan_text(text, secrets or {})
        report.exact = detailed.exact
        report.prefix = detailed.prefix
        report.phone = detailed.phone
        report.transcripts_total = detailed.transcripts_total
        report.transcripts_non_wake = detailed.transcripts_non_wake
    except Exception:
        # Unreadable as text: still look for the exact secret bytes.
        try:
            raw = path.read_bytes()
        except OSError:
            return report
        for name, value in (secrets or {}).items():
            n = raw.count(value.encode("utf-8"))
            if n:
                report.exact[name] = n
    return report


def scan_paths(
    paths: Iterable[Path],
    secrets: Optional[dict[str, str]] = None,
) -> list[FileReport]:
    resolved = secrets if secrets is not None else {}
    return [scan_file(p, resolved) for p in paths]


def log_files(log_dir: Path, include_metrics: bool = True) -> list[Path]:
    """Every file in the log directory, rotations included.

    ``buggu_debug.log`` rotates at 1 MB with ``backupCount=2``, so a leaked key
    can survive in ``buggu_debug.log.1`` after the live file has moved on. That
    is exactly the file people forget to check.
    """
    log_dir = Path(log_dir)
    if not log_dir.is_dir():
        return []
    out: list[Path] = []
    for p in sorted(log_dir.iterdir()):
        if not p.is_file():
            continue
        name = p.name.lower()
        if name.startswith("buggu_debug.log") or name.endswith(".log"):
            out.append(p)
        elif include_metrics and name.startswith("metrics") and name.endswith(".json"):
            out.append(p)
    return out


# --------------------------------------------------------------------- masking
def _mask_exact(text: str, secrets: dict[str, str]) -> str:
    # Longest first, so a key that contains another one is replaced whole.
    for value in sorted(secrets.values(), key=len, reverse=True):
        if value and value in text:
            text = text.replace(value, MARK_SECRET)
    return text


def _mask_transcript_line(line: str) -> str:
    """Replace the spoken text of a non-wake transcript, keep the metadata."""
    for pattern in _TRANSCRIPT_PATTERNS:
        m = pattern.search(line)
        if not m:
            continue
        if _is_wake_transcript(m.group("text")):
            return line
        return line[: m.start("text")] + MARK_TRANSCRIPT
    return line


def _mask_prefixes(line: str) -> str:
    """Mask provider-shaped keys, but only the unambiguous prefixes.

    ``deepgram-hex`` is intentionally excluded: a 40-character hex string is
    also what a git hash looks like, and rewriting those would corrupt commit
    messages and build ids that people need. Detection still reports them, so a
    human can look; only the exact-value layer rewrites a bare hex secret, and
    only when it is one of the keys actually in the store.
    """
    for label, pattern in PROVIDER_KEY_PATTERNS:
        if label in _MASKABLE_PREFIXES:
            line = pattern.sub(MARK_KEY, line)
    return line


_MASKABLE_PREFIXES = frozenset({"groq", "gemini", "openrouter", "cerebras", "jwt"})


def mask_text(text: str, secrets: Optional[dict[str, str]] = None) -> str:
    """Mask every class of finding, leaving the rest of the line intact.

    Order matters: exact values first (they may contain a prefix that a later
    rule would half-eat), then the named prefixes, then ``redact_pii`` for
    phones/emails/generic key shapes, then transcripts. The caller re-scans the
    result and only writes it if no secret or phone survives.
    """
    from .secrets_mgr import redact_pii

    secrets = secrets or {}
    out = _mask_exact(text, secrets)
    # splitlines() without keepends drops the trailing newline, which made a
    # clean file look "changed" on every rewrite. Keep the line endings.
    out = "".join(_mask_prefixes(line) for line in out.splitlines(keepends=True))
    out = redact_pii(out)
    out = "".join(_mask_transcript_line(line) for line in out.splitlines(keepends=True))
    return out


def rewrite_file(path: Path, secrets: Optional[dict[str, str]] = None) -> tuple[bool, FileReport]:
    """Mask a file in place, atomically, and only if the result scans clean.

    Returns ``(changed, report_after)``. A ``.bak`` copy is written next to the
    original before anything is replaced: masking can destroy debugging value,
    and this must be reversible without git.
    """
    secrets = secrets or {}
    path = Path(path)
    original = path.read_text(encoding="utf-8", errors="replace")
    masked = mask_text(original, secrets)

    after = _scan_text(masked, secrets)
    if after.blocking_hits:
        # Do not write a half-scrubbed file and call it done.
        return False, after

    if masked == original:
        return False, after

    backup = path.with_suffix(path.suffix + ".bak")
    if not backup.exists():
        backup.write_text(original, encoding="utf-8")

    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(masked, encoding="utf-8")
    tmp.replace(path)
    return True, after
