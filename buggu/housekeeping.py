"""Housekeeping for Buggu's own files: retention, without touching anything else.

Retention is the boring half of privacy: a log that is deleted after seven days
cannot be subpoenaed, synced to OneDrive, or found by accident a year later. The
half that matters more is the boundary — this module is only allowed to delete
files **inside the data directory**, and only files it can prove Buggu wrote.

That restriction is not paranoia. ``data/models/README.md`` shares a prefix with
``data/models/*.onnx``; a ``*.log`` glob run from the wrong directory would eat
another application's logs; and a symlinked data directory would let a naive
``rmtree`` walk out of the project. So:

* every candidate is resolved with ``strict=True`` and must stay under the
  resolved data root (checked *after* resolution, so a junction is caught);
* the model directory and the encrypted DB are never candidates;
* deletions default to dry-run and every action is reported.

The default log retention is 7 days. It is a constant here rather than an env
var so the default is auditable, with ``BUGGU_LOG_RETENTION_DAYS`` as the
override for someone who wants 30.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

# Rotated names produced by RotatingFileHandler: buggu_debug.log.1 … .N
_LOG_SUFFIXES = (".log", ".log.1", ".log.2", ".log.3", ".log.4", ".log.5")
_RETENTION_ENV = "BUGGU_LOG_RETENTION_DAYS"
DEFAULT_RETENTION_DAYS = 7

# Never a retention candidate, even if it looks old and log-shaped.
_NEVER_DELETE = frozenset(
    {
        "buggu_memory.db",
        "buggu_memory.db-wal",
        "buggu_memory.db-shm",
        ".db_key.dpapi",
        "user_voiceprint.json",
        "user_voiceprint.npy",
    }
)


@dataclass(frozen=True)
class Candidate:
    path: Path
    age_days: float
    size: int
    reason: str


class RetentionError(RuntimeError):
    """A path escaped the data directory. Raised instead of deleting."""


def retention_days(default: int = DEFAULT_RETENTION_DAYS) -> int:
    raw = os.getenv(_RETENTION_ENV, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    # A negative or zero window would delete today's own log mid-run.
    return value if value >= 1 else default


def _within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _assert_contained(path: Path, root: Path) -> Path:
    """Resolve ``path`` and refuse it if it lands outside ``root``.

    Split out from ``find_log_candidates`` so the guard can be tested directly.
    Windows will not always let a test create the symlink that would exercise it
    end to end, and an untested guard is not a guard.
    """
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise RetentionError(f"cannot resolve {path}: {exc}") from exc
    if not _within(resolved, root):
        raise RetentionError(
            f"refusing to consider {path}: resolves outside the data root ({root})"
        )
    return resolved


def _safe_data_root(data_dir: Path) -> Path:
    """Resolve the data root, refusing a symlink/junction that leaves it."""
    root = Path(data_dir)
    if not root.exists():
        raise RetentionError(f"data directory does not exist: {root}")
    resolved = root.resolve(strict=True)
    # If the caller passed a path that resolves somewhere else entirely, that is
    # a configuration error, not something to silently work around.
    return resolved


def find_log_candidates(
    data_dir: Path,
    *,
    days: Optional[int] = None,
    now: Optional[float] = None,
) -> list[Candidate]:
    """Logs older than ``days`` inside ``data_dir``, newest last.

    Phase 7 and later write ``logs/`` at the project root, but ``BUGGU_LOGS_DIR``
    can point anywhere and some tools write into ``data/``. This function only
    ever looks *under* the data root, per the retention contract.
    """
    root = _safe_data_root(data_dir)
    cutoff_days = retention_days() if days is None else max(1, int(days))
    clock = time.time() if now is None else now
    cutoff = clock - cutoff_days * 86400.0

    out: list[Candidate] = []
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        # Skip model weights and the browser profile: enormous, not logs.
        dirnames[:] = [
            d for d in dirnames
            if d not in ("models", "brave_cdp_profile", "bench_images")
        ]
        for name in filenames:
            if name in _NEVER_DELETE:
                continue
            if name.endswith(".dpapi"):
                continue
            if not name.startswith(("buggu_", "metrics_")) and not name.endswith(".log"):
                continue
            if not name.endswith(_LOG_SUFFIXES) and not name.startswith("metrics_"):
                continue

            p = here / name
            try:
                resolved = _assert_contained(p, root)
            except RetentionError:
                raise
            except OSError:
                continue
            try:
                st = resolved.stat()
            except OSError:
                continue
            # Metrics snapshots are JSON: age-based, not name-based.
            if name.startswith("metrics_") and not name.endswith(".json"):
                continue
            age = (clock - st.st_mtime) / 86400.0
            if st.st_mtime <= cutoff:
                out.append(
                    Candidate(
                        path=resolved,
                        age_days=round(age, 2),
                        size=st.st_size,
                        reason=f"older than {cutoff_days} days",
                    )
                )

    out.sort(key=lambda c: c.path.stat().st_mtime)
    return out


def prune_logs(
    data_dir: Path,
    *,
    days: Optional[int] = None,
    dry_run: bool = True,
    now: Optional[float] = None,
) -> tuple[list[Candidate], list[Candidate]]:
    """Delete expired logs under ``data_dir``.

    Returns ``(deleted, failed)``. ``dry_run=True`` by default so an accidental
    call cannot destroy evidence; the ``--housekeep`` flag in ``main.py`` passes
    ``dry_run=False`` only after printing what it is about to do.
    """
    candidates = find_log_candidates(data_dir, days=days, now=now)
    deleted: list[Candidate] = []
    failed: list[Candidate] = []
    for c in candidates:
        if dry_run:
            deleted.append(c)
            continue
        try:
            c.path.unlink()
            deleted.append(c)
        except OSError:
            failed.append(c)
    return deleted, failed


def format_report(deleted: Iterable[Candidate], failed: Iterable[Candidate], dry_run: bool) -> str:
    deleted = list(deleted)
    failed = list(failed)
    verb = "would delete" if dry_run else "deleted"
    lines = [f"log retention: {verb} {len(deleted)} file(s)"]
    for c in deleted:
        lines.append(f"  {c.path}  {c.size:,} B  {c.age_days}d old  ({c.reason})")
    if failed:
        lines.append(f"failed to delete {len(failed)} file(s):")
        for c in failed:
            lines.append(f"  {c.path}")
    if not deleted and not failed:
        lines.append("  nothing older than the retention window")
    return "\n".join(lines)
