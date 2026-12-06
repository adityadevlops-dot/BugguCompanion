"""Local-first encrypted memory: facts + sqlite-vec/fastembed top-k, habit log, speech adapt, retention."""

from datetime import datetime, timedelta
import sqlite3
import struct
import threading
from typing import Any, Optional

import sqlite_vec

from .config import DB_PATH
from .secrets_mgr import decrypt_col, encrypt_col, redact_pii, should_refuse_persist

_LOCK = threading.RLock()
_EMBEDDER = None
_EMBED_DIM = 384


def _get_embedder():
    global _EMBEDDER
    if _EMBEDDER is None:
        from fastembed import TextEmbedding

        _EMBEDDER = TextEmbedding(model_name="BAAI/bge-small-en-v1.5")
    return _EMBEDDER


def _embed_text(text: str) -> bytes:
    """Compute 384-dim float32 embedding via local ONNX fastembed, packed for sqlite-vec."""
    emb = list(_get_embedder().embed([text]))[0]
    return struct.pack(f"{len(emb)}f", *[float(x) for x in emb])


def _get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)
    return conn


def init_db() -> None:
    """Create all local-first memory tables and sqlite-vec virtual table."""
    with _LOCK, _get_conn() as conn:
        conn.executescript(
            f"""
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                due_time TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                completed_at TEXT DEFAULT '',
                last_reminded_at TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL DEFAULT 'general',
                key_text TEXT NOT NULL,
                value_text TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS facts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fact_type TEXT NOT NULL DEFAULT 'general',
                key_text TEXT NOT NULL,
                value_enc TEXT NOT NULL,
                confidence REAL NOT NULL DEFAULT 0.9,
                source_turn INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS vec_facts USING vec0(
                fact_id INTEGER PRIMARY KEY,
                embedding float[{_EMBED_DIM}]
            );

            CREATE TABLE IF NOT EXISTS habit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                utterance_redacted TEXT NOT NULL,
                resolved_action TEXT NOT NULL,
                undone_or_corrected INTEGER NOT NULL DEFAULT 0,
                corrected_to TEXT DEFAULT '',
                processed INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS speech_adapt (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                term TEXT NOT NULL UNIQUE,
                category TEXT NOT NULL DEFAULT 'app',
                hit_count INTEGER NOT NULL DEFAULT 1,
                mis_transcription TEXT DEFAULT '',
                canonical TEXT DEFAULT '',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS file_ops (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                op_type TEXT NOT NULL,
                src_path TEXT NOT NULL,
                dst_path TEXT DEFAULT '',
                backup_path TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS contacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                display_name TEXT NOT NULL,
                phone_e164 TEXT NOT NULL,
                aliases TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS study_sessions (
                id TEXT PRIMARY KEY,
                goal TEXT NOT NULL DEFAULT '',
                planned_min INTEGER NOT NULL DEFAULT 60,
                strictness TEXT NOT NULL DEFAULT 'normal',
                paper_study INTEGER NOT NULL DEFAULT 0,
                started REAL NOT NULL DEFAULT 0.0,
                ended REAL NOT NULL DEFAULT 0.0,
                state TEXT NOT NULL DEFAULT 'SETUP',
                score_json TEXT NOT NULL DEFAULT '{{}}',
                checkpoint_json TEXT NOT NULL DEFAULT '{{}}'
            );

            CREATE TABLE IF NOT EXISTS study_segments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                start REAL NOT NULL,
                end REAL NOT NULL DEFAULT 0.0,
                meta_json TEXT NOT NULL DEFAULT '{{}}'
            );

            CREATE TABLE IF NOT EXISTS study_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                ts REAL NOT NULL,
                type TEXT NOT NULL,
                severity TEXT NOT NULL DEFAULT 'info',
                detail_json TEXT NOT NULL DEFAULT '{{}}',
                user_feedback TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS study_rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL DEFAULT '',
                scope TEXT NOT NULL,
                kind TEXT NOT NULL,
                value TEXT NOT NULL,
                action TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'user'
            );

            CREATE TABLE IF NOT EXISTS study_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                text TEXT NOT NULL,
                est_min INTEGER NOT NULL DEFAULT 0,
                done INTEGER NOT NULL DEFAULT 0
            );
            """
        )


# --- Tasks ---
def add_task(title: str, due_time: str = "") -> int:
    now = datetime.now().isoformat(timespec="seconds")
    with _LOCK, _get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO tasks (title, status, due_time, created_at) VALUES (?, 'pending', ?, ?)",
            (redact_pii(title.strip()), due_time.strip(), now),
        )
        return int(cur.lastrowid)


def list_tasks(status: str = "pending") -> list[dict[str, Any]]:
    with _LOCK, _get_conn() as conn:
        if status == "all":
            rows = conn.execute("SELECT * FROM tasks ORDER BY id DESC").fetchall()
        else:
            rows = conn.execute("SELECT * FROM tasks WHERE status = ? ORDER BY id ASC", (status,)).fetchall()
        return [dict(r) for r in rows]


def complete_task(task_id_or_title: str) -> bool:
    now = datetime.now().isoformat(timespec="seconds")
    with _LOCK, _get_conn() as conn:
        if str(task_id_or_title).isdigit():
            cur = conn.execute(
                "UPDATE tasks SET status = 'done', completed_at = ? WHERE id = ? AND status = 'pending'",
                (now, int(task_id_or_title)),
            )
            return cur.rowcount > 0
        cur = conn.execute(
            "UPDATE tasks SET status = 'done', completed_at = ? WHERE lower(title) LIKE ? AND status = 'pending'",
            (now, f"%{task_id_or_title.lower().strip()}%"),
        )
        return cur.rowcount > 0


def mark_task_reminded(task_id: int) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    with _LOCK, _get_conn() as conn:
        conn.execute("UPDATE tasks SET last_reminded_at = ? WHERE id = ?", (now, task_id))


# --- Layer (a): Encrypted Facts + Top-K Vector Retrieval ---
def save_memory(
    key_text: str,
    value_text: str,
    category: str = "general",
    confidence: float = 0.9,
    source_turn: int = 0,
    index_vector: bool = True,
) -> int:
    if should_refuse_persist(key_text) or should_refuse_persist(value_text):
        raise ValueError("Refused: OTPs, passwords, and government IDs are never persisted.")

    clean_key = redact_pii(key_text.strip())
    clean_val = redact_pii(value_text.strip())
    enc_val = encrypt_col(clean_val)
    now = datetime.now().isoformat(timespec="seconds")

    with _LOCK, _get_conn() as conn:
        existing = conn.execute(
            "SELECT id FROM facts WHERE lower(key_text) = ?", (clean_key.lower(),)
        ).fetchone()
        if existing:
            fid = int(existing["id"])
            conn.execute(
                "UPDATE facts SET fact_type = ?, value_enc = ?, confidence = ?, source_turn = ?, updated_at = ? WHERE id = ?",
                (category.strip(), enc_val, confidence, source_turn, now, fid),
            )
        else:
            cur = conn.execute(
                """
                INSERT INTO facts (fact_type, key_text, value_enc, confidence, source_turn, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (category.strip(), clean_key, enc_val, confidence, source_turn, now, now),
            )
            fid = int(cur.lastrowid)

        if index_vector:
            try:
                vec = _embed_text(f"{clean_key}: {clean_val}")
                conn.execute("DELETE FROM vec_facts WHERE fact_id = ?", (fid,))
                conn.execute("INSERT INTO vec_facts (fact_id, embedding) VALUES (?, ?)", (fid, vec))
            except Exception:
                pass
        return fid


def retrieve_top_k_facts(query: str, k: int = 4) -> list[dict[str, Any]]:
    """Retrieve only top-k relevant facts via sqlite-vec + fastembed."""
    if not query.strip():
        return []
    try:
        q_vec = _embed_text(redact_pii(query))
        with _LOCK, _get_conn() as conn:
            rows = conn.execute(
                """
                SELECT f.id, f.fact_type, f.key_text, f.value_enc, f.confidence, f.updated_at, v.distance
                FROM vec_facts v
                JOIN facts f ON f.id = v.fact_id
                WHERE v.embedding MATCH ? AND k = ?
                ORDER BY v.distance ASC
                """,
                (q_vec, k),
            ).fetchall()
            return [
                {
                    "id": r["id"],
                    "type": r["fact_type"],
                    "key": r["key_text"],
                    "value": decrypt_col(r["value_enc"]),
                    "confidence": r["confidence"],
                }
                for r in rows
            ]
    except Exception:
        return search_memories(query, limit=k)


def search_memories(query: str, limit: int = 5) -> list[dict[str, Any]]:
    q = f"%{query.lower().strip()}%"
    with _LOCK, _get_conn() as conn:
        rows = conn.execute("SELECT * FROM facts ORDER BY updated_at DESC LIMIT 50").fetchall()
        out = []
        for r in rows:
            val = decrypt_col(r["value_enc"])
            if not query.strip() or q.strip("%") in r["key_text"].lower() or q.strip("%") in val.lower():
                out.append({"id": r["id"], "type": r["fact_type"], "key": r["key_text"], "value": val})
                if len(out) >= limit:
                    break
        return out


def forget_memory(query: str) -> int:
    """Voice command 'ye bhool jao': hard delete matching facts & vectors."""
    q = query.lower().strip()
    if not q:
        return 0
    deleted = 0
    with _LOCK, _get_conn() as conn:
        rows = conn.execute("SELECT id, key_text, value_enc FROM facts").fetchall()
        for r in rows:
            val = decrypt_col(r["value_enc"]).lower()
            if q in r["key_text"].lower() or q in val:
                conn.execute("DELETE FROM facts WHERE id = ?", (r["id"],))
                conn.execute("DELETE FROM vec_facts WHERE fact_id = ?", (r["id"],))
                deleted += 1
        conn.execute("DELETE FROM memories WHERE lower(key_text) LIKE ? OR lower(value_text) LIKE ?", (f"%{q}%", f"%{q}%"))
    return deleted


def export_memories() -> dict[str, Any]:
    """Voice command 'meri memory dikhao': export decrypted facts, contacts, and habits."""
    with _LOCK, _get_conn() as conn:
        facts = [
            {"id": r["id"], "type": r["fact_type"], "key": r["key_text"], "value": decrypt_col(r["value_enc"]), "confidence": r["confidence"]}
            for r in conn.execute("SELECT * FROM facts ORDER BY id DESC").fetchall()
        ]
        adapt = [dict(r) for r in conn.execute("SELECT term, category, hit_count, mis_transcription, canonical FROM speech_adapt ORDER BY hit_count DESC LIMIT 20").fetchall()]
        habits = [dict(r) for r in conn.execute("SELECT utterance_redacted, resolved_action, undone_or_corrected FROM habit_log ORDER BY id DESC LIMIT 20").fetchall()]
    return {"facts": facts, "speech_adaptation": adapt, "recent_habits": habits}


# --- Layer (b): Habit / Correction Log + Session Batch Learner ---
def log_habit(utterance: str, resolved_action: str, undone_or_corrected: bool = False, corrected_to: str = "") -> int:
    now = datetime.now().isoformat(timespec="seconds")
    with _LOCK, _get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO habit_log (utterance_redacted, resolved_action, undone_or_corrected, corrected_to, created_at) VALUES (?, ?, ?, ?, ?)",
            (redact_pii(utterance), resolved_action, int(undone_or_corrected), redact_pii(corrected_to), now),
        )
        return int(cur.lastrowid)


def run_session_learning_batch() -> int:
    """Background batch after session: promote repeated corrections (2+) into preference facts."""
    promoted = 0
    with _LOCK, _get_conn() as conn:
        rows = conn.execute(
            """
            SELECT utterance_redacted, corrected_to, COUNT(*) as cnt
            FROM habit_log
            WHERE undone_or_corrected = 1 AND corrected_to != '' AND processed = 0
            GROUP BY lower(utterance_redacted), lower(corrected_to)
            """
        ).fetchall()
        for r in rows:
            if r["cnt"] >= 2:
                save_memory(f"alias:{r['utterance_redacted']}", r["corrected_to"], category="preference", confidence=0.85, index_vector=False)
                promoted += 1
        conn.execute("UPDATE habit_log SET processed = 1 WHERE processed = 0")
    return promoted


# --- Layer (c): Speech Adaptation ---
def record_speech_term(term: str, category: str = "app", mis_transcription: str = "", canonical: str = "") -> None:
    now = datetime.now().isoformat(timespec="seconds")
    clean = redact_pii(term.strip())
    if not clean:
        return
    with _LOCK, _get_conn() as conn:
        row = conn.execute("SELECT id, hit_count FROM speech_adapt WHERE lower(term) = ?", (clean.lower(),)).fetchone()
        if row:
            conn.execute(
                "UPDATE speech_adapt SET hit_count = ?, mis_transcription = COALESCE(NULLIF(?, ''), mis_transcription), canonical = COALESCE(NULLIF(?, ''), canonical), updated_at = ? WHERE id = ?",
                (int(row["hit_count"]) + 1, mis_transcription, canonical, now, row["id"]),
            )
        else:
            conn.execute(
                "INSERT INTO speech_adapt (term, category, hit_count, mis_transcription, canonical, updated_at) VALUES (?, ?, 1, ?, ?, ?)",
                (clean, category, mis_transcription, canonical, now),
            )


def get_speech_keyterms(limit: int = 12) -> list[str]:
    with _LOCK, _get_conn() as conn:
        rows = conn.execute("SELECT term FROM speech_adapt ORDER BY hit_count DESC LIMIT ?", (limit,)).fetchall()
        return [r["term"] for r in rows]


# --- Messages + 30-day Retention ---
def add_message(role: str, content: str) -> None:
    if should_refuse_persist(content):
        content = "[REDACTED_SENSITIVE_MESSAGE]"
    else:
        content = redact_pii(content)
    now = datetime.now().isoformat(timespec="seconds")
    with _LOCK, _get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (role, content, created_at) VALUES (?, ?, ?)",
            (role, encrypt_col(content), now),
        )


def get_recent_messages(limit: int = 10) -> list[dict[str, str]]:
    with _LOCK, _get_conn() as conn:
        rows = conn.execute("SELECT role, content FROM messages ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [{"role": r["role"], "content": decrypt_col(r["content"])} for r in reversed(rows)]


def apply_retention_policy(days: int = 30) -> int:
    """Summarise/purge raw messages older than `days`."""
    cutoff = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    with _LOCK, _get_conn() as conn:
        old = conn.execute("SELECT COUNT(*) as cnt FROM messages WHERE created_at < ?", (cutoff,)).fetchone()
        cnt = int(old["cnt"]) if old else 0
        if cnt > 0:
            conn.execute("DELETE FROM messages WHERE created_at < ?", (cutoff,))
        return cnt


# --- File Ops & Encrypted Contacts ---
def log_file_op(op_type: str, src_path: str, dst_path: str = "", backup_path: str = "") -> int:
    now = datetime.now().isoformat(timespec="seconds")
    with _LOCK, _get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO file_ops (op_type, src_path, dst_path, backup_path, created_at) VALUES (?, ?, ?, ?, ?)",
            (op_type, src_path, dst_path, backup_path, now),
        )
        return int(cur.lastrowid)


def pop_last_file_op() -> dict[str, Any] | None:
    with _LOCK, _get_conn() as conn:
        row = conn.execute("SELECT * FROM file_ops ORDER BY id DESC LIMIT 1").fetchone()
        if not row:
            return None
        conn.execute("DELETE FROM file_ops WHERE id = ?", (row["id"],))
        return dict(row)


def upsert_contact(display_name: str, phone_e164: str, aliases: str = "") -> int:
    now = datetime.now().isoformat(timespec="seconds")
    enc_phone = encrypt_col(phone_e164.strip())
    with _LOCK, _get_conn() as conn:
        row = conn.execute("SELECT id FROM contacts WHERE lower(display_name) = ?", (display_name.lower().strip(),)).fetchone()
        if row:
            conn.execute(
                "UPDATE contacts SET phone_e164 = ?, aliases = ?, created_at = ? WHERE id = ?",
                (enc_phone, aliases.strip(), now, row["id"]),
            )
            cid = int(row["id"])
        else:
            cur = conn.execute(
                "INSERT INTO contacts (display_name, phone_e164, aliases, created_at) VALUES (?, ?, ?, ?)",
                (display_name.strip(), enc_phone, aliases.strip(), now),
            )
            cid = int(cur.lastrowid)
    record_speech_term(display_name, category="contact")
    return cid


def list_contacts() -> list[dict[str, Any]]:
    with _LOCK, _get_conn() as conn:
        rows = conn.execute("SELECT * FROM contacts ORDER BY display_name ASC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["phone_e164"] = decrypt_col(d["phone_e164"])
            out.append(d)
        return out


def resolve_contact(spoken_name: str) -> dict[str, Any] | None:
    from rapidfuzz import fuzz

    q = spoken_name.lower().strip()
    contacts = list_contacts()
    best_score = 0.0
    best_row = None
    for c in contacts:
        candidates = [c["display_name"].lower()] + [
            a.strip().lower() for a in (c.get("aliases") or "").split(",") if a.strip()
        ]
        for cand in candidates:
            if q == cand:
                return c
            score = fuzz.ratio(q, cand)
            if score > best_score:
                best_score = score
                best_row = c
    return best_row if best_score >= 72 else None


def migrate_legacy_db() -> dict[str, int]:
    """Migrate legacy memories -> encrypted facts+vec_facts, and encrypt plaintext contacts/messages."""
    stats = {"facts_migrated": 0, "messages_encrypted": 0, "contacts_encrypted": 0}
    with _LOCK, _get_conn() as conn:
        legacy = conn.execute("SELECT * FROM memories").fetchall()
        for r in legacy:
            if not should_refuse_persist(r["key_text"]) and not should_refuse_persist(r["value_text"]):
                save_memory(r["key_text"], r["value_text"], category=r["category"], index_vector=False)
                stats["facts_migrated"] += 1
        if legacy:
            conn.execute("DELETE FROM memories")

        for r in conn.execute("SELECT id, content FROM messages").fetchall():
            if not str(r["content"]).startswith("enc:"):
                conn.execute("UPDATE messages SET content = ? WHERE id = ?", (encrypt_col(redact_pii(r["content"])), r["id"]))
                stats["messages_encrypted"] += 1

        for r in conn.execute("SELECT id, phone_e164 FROM contacts").fetchall():
            if not str(r["phone_e164"]).startswith("enc:"):
                conn.execute("UPDATE contacts SET phone_e164 = ? WHERE id = ?", (encrypt_col(r["phone_e164"]), r["id"]))
                stats["contacts_encrypted"] += 1
    return stats


init_db()
