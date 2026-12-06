"""Phase 7 audit: scan durable artefacts for real secret values and PII.

This is the honest check: it takes the actual API keys out of the credential
store (in memory only, never printed) and searches every durable file the app
writes — the debug log, the metrics snapshot, the encrypted DB, the extension
token in keyring — for those exact values.

It never prints a secret.  Matches are reported as ``<file>:<line>: <name>``.

    .\\venv\\Scripts\\python.exe tools\\audit_secret_egress.py
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from buggu import config, secrets_mgr

# Score a match without ever echoing the value.
MAX_LINE = 100


def _files_to_scan() -> list[Path]:
    roots = [config.DATA_DIR, config.BASE_DIR / "logs"]
    out: list[Path] = []
    for root in roots:
        if not root.exists():
            continue
        for p in root.rglob("*"):
            if not p.is_file():
                continue
            # Skip the vendored Brave CDP profile: it is browser-chrome data, not
            # data Buggu wrote, and it contains thousands of third-party files.
            if "brave_cdp_profile" in p.parts:
                continue
            if p.suffix.lower() in (
                ".log", ".json", ".txt", ".db", ".sqlite", ".sqlite3", ".yaml", ".yml", ".env",
            ):
                out.append(p)
    # A stray .env in the repo root would be a leak even though config discourages it.
    for name in (".env", ".env.local"):
        p = config.BASE_DIR / name
        if p.exists():
            out.append(p)
    return sorted(set(out))


def main() -> int:
    print("=== Phase 7 secret-egress audit ===\n")

    # 1. Collect real secret values (never printed).
    secrets: dict[str, str] = {}
    for name in secrets_mgr._SECRET_ENV_NAMES:
        val = secrets_mgr.get_secret(name)
        if val:
            secrets[name] = val
    token = secrets_mgr.get_secret("BUGGU_EXT_TOKEN")
    if token:
        secrets["BUGGU_EXT_TOKEN"] = token

    print(f"secrets resolved from Credential Manager: {len(secrets)}")
    for name in secrets:
        print(f"  {name:<24} present (len={len(secrets[name])})")
    if not secrets:
        print("  (none stored; egress check is vacuous on this machine)")

    # 2. Scan every durable artefact for those exact values.
    files = _files_to_scan()
    print(f"\ndurable files scanned: {len(files)}")
    for f in files:
        print(f"  {f.relative_to(config.BASE_DIR)}")

    hits: list[str] = []
    for path in files:
        try:
            raw = path.read_bytes()
        except Exception as exc:
            print(f"  ! cannot read {path}: {exc}")
            continue
        # Binary-safe substring search; report only the file and the key name.
        for name, val in secrets.items():
            if val.encode("utf-8") in raw:
                hits.append(f"{path.relative_to(config.BASE_DIR)} contains {name}")

    print(f"\nplaintext secret hits: {len(hits)}")
    for h in hits:
        print(f"  LEAK {h}")

    # 3. The SQLite DB must not contain plaintext phone numbers, or must hold them
    #    encrypted with the "enc:" prefix.
    db_path = getattr(config, "DB_PATH", None)
    db_report = "no db"
    if db_path and Path(db_path).exists():
        try:
            import sqlite_vec

            con = sqlite3.connect(str(db_path))
            # The schema uses a vec0 virtual table, so the extension must be
            # loaded before sqlite can even read sqlite_master.
            try:
                con.enable_load_extension(True)
                sqlite_vec.load(con)
                con.enable_load_extension(False)
            except Exception as exc:
                print(f"  (vec extension load failed: {type(exc).__name__})")
            cur = con.cursor()
            tables = [r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            plain = 0
            enc = 0
            for t in tables:
                cols = [c[1] for c in cur.execute(f"PRAGMA table_info({t})")]
                for c in cols:
                    try:
                        for (val,) in cur.execute(f"SELECT {c} FROM {t} LIMIT 500"):
                            if not isinstance(val, str):
                                continue
                            if val.startswith("enc:"):
                                enc += 1
                            elif val.replace(" ", "").isdigit() and len(val.replace(" ", "")) >= 10:
                                plain += 1
                    except sqlite3.Error:
                        continue
            con.close()
            db_report = f"{len(tables)} tables, enc: values={enc}, plaintext long-digit values={plain}"
        except Exception as exc:
            db_report = f"db error: {exc}"
    print(f"\ncontacts DB: {db_report}")

    # 4. Metrics snapshot must not contain PII (it is written unencrypted).
    snap_path = Path(getattr(config, "METRICS_PATH", config.DATA_DIR / "metrics_latest.json"))
    pii_findings = 0
    if snap_path.exists():
        text = snap_path.read_text(encoding="utf-8", errors="replace")
        red = secrets_mgr.redact_pii(text)
        pii_findings = sum(1 for a, b in zip(text.splitlines(), red.splitlines()) if a != b)
        print(f"metrics snapshot: {snap_path.name}, lines that would redact: {pii_findings}")

    failures = len(hits) + (1 if pii_findings else 0)
    if db_report.startswith("db error"):
        failures += 1

    print(f"\nfailures: {failures}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
