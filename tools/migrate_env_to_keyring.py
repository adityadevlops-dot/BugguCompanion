"""Phase 7: move plaintext API keys out of `.env` and into Windows Credential Manager.

Finding (docs/PHASE_7_REPORT.md): `.env` contained GROQ/DEEPGRAM/GEMINI keys in
plaintext. They were *also* already in Credential Manager, so `.env` was a
redundant second copy — the file is gitignored, but a plaintext secret at rest is
still a plaintext secret.

This tool is deliberately not automatic. It backs up the values (DPAPI-encrypted,
so the backup is not another plaintext secret) and refuses to blank a line unless
the credential store already holds the same value.

    # dry run (default): show what would change, touch nothing
    .\\venv\\Scripts\\python.exe tools\\migrate_env_to_keyring.py

    # apply: move values to keyring, blank them in .env, write encrypted backup
    .\\venv\\Scripts\\python.exe tools\\migrate_env_to_keyring.py --apply
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from buggu import config, secrets_mgr

ENV_PATH = Path(config.BASE_DIR) / ".env"
BACKUP_PATH = Path(config.DATA_DIR) / ".env.keyring_backup.dpapi"


def _parse_env(text: str) -> list[tuple[str, str, str]]:
    """Return (key, value, raw_line) for assignment lines."""
    rows: list[tuple[str, str, str]] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or "=" not in raw:
            continue
        key, _, value = raw.partition("=")
        rows.append((key.strip(), value.strip(), raw))
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="actually modify .env (default is dry run)")
    args = ap.parse_args()

    if not ENV_PATH.exists():
        print(f"no .env at {ENV_PATH}; nothing to migrate")
        return 0

    text = ENV_PATH.read_text(encoding="utf-8")
    rows = _parse_env(text)

    key_names = set(secrets_mgr._SECRET_ENV_NAMES)
    planned: list[tuple[str, str]] = []
    blocked: list[str] = []

    print(f"=== .env secret migration {'(APPLY)' if args.apply else '(dry run)'} ===")
    print(f"file: {ENV_PATH}\n")
    print(f"{'name':<26} {'in .env':<9} {'in keyring':<11} action")
    print("-" * 78)
    for key, value, _raw in rows:
        if key not in key_names:
            continue
        has_env = bool(value)
        stored = secrets_mgr.get_secret(key)
        has_keyring = bool(stored)
        if not has_env:
            action = "skip (empty)"
        elif has_keyring and stored != value:
            action = "BLOCKED (keyring differs)"
            blocked.append(key)
        elif has_keyring:
            action = "blank .env (already in keyring)"
            planned.append((key, value))
        else:
            action = "store in keyring, then blank .env"
            planned.append((key, value))
        print(f"{key:<26} {str(has_env):<9} {str(has_keyring):<11} {action}")

    if blocked:
        print(
            f"\nrefusing to touch {blocked}: the credential store holds a *different* "
            "value, so blanking .env could lose the key the app actually uses. "
            "Resolve by hand first."
        )

    # Preserve non-secret settings and comments verbatim.
    new_lines: list[str] = []
    planned_keys = {k for k, _v in planned}
    for raw in text.splitlines():
        stripped = raw.strip()
        if stripped and not stripped.startswith("#") and "=" in raw:
            key = raw.partition("=")[0].strip()
            if key in planned_keys:
                new_lines.append(f"# {key} -> Windows Credential Manager (BugguAI); see docs/PHASE_7_REPORT.md")
                new_lines.append(f"{key}=")
                continue
        new_lines.append(raw)
    new_text = "\n".join(new_lines) + ("\n" if text.endswith("\n") else "")

    print(f"\nlines that would change: {len(planned)}")

    if not args.apply:
        print("\ndry run: no files modified. Re-run with --apply to migrate.")
        return 0 if not blocked else 1

    if not planned:
        print("\nnothing to migrate")
        return 0 if not blocked else 1

    # Encrypted, DPAPI-protected backup so the migration is reversible without
    # creating a second plaintext copy of the keys.
    import win32crypt

    backup_payload = "\n".join(f"{k}={v}" for k, v in planned).encode("utf-8")
    protected = win32crypt.CryptProtectData(backup_payload, "BugguEnvBackup", None, None, None, 0)
    BACKUP_PATH.parent.mkdir(parents=True, exist_ok=True)
    BACKUP_PATH.write_bytes(protected)
    print(f"encrypted backup written: {BACKUP_PATH} ({len(protected)} bytes)")

    for key, value in planned:
        if not secrets_mgr.get_secret(key):
            secrets_mgr.set_secret(key, value)
    ENV_PATH.write_text(new_text, encoding="utf-8")
    print(f"rewrote {ENV_PATH}")

    # Verify the app can still resolve every migrated key.
    print("\nverification:")
    failures = 0
    for key, value in planned:
        got = secrets_mgr.get_secret(key)
        ok = bool(got) and got == value
        failures += 0 if ok else 1
        print(f"  {key:<26} resolvable={bool(got)} match={got == value}")
    print(f"\nfailures: {failures}")
    return 0 if failures == 0 and not blocked else 1


if __name__ == "__main__":
    sys.exit(main())
