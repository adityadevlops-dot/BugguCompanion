"""Tests for Prompt 6: keyring, DPAPI encryption, PII refusal/redaction, top-k sqlite-vec, habits, migration.

Marked ``live``: this script migrates .env keys into Windows Credential Manager and
writes to the real encrypted DB at ``data/buggu_memory.db``.  Run it explicitly:

    .\\venv\\Scripts\\python.exe -m pytest tests/test_memory_and_security.py -m live
    .\\venv\\Scripts\\python.exe tests/test_memory_and_security.py
"""

import pytest

from buggu import memory, secrets_mgr, tools, world_state

pytestmark = pytest.mark.live


def main() -> None:
    # 1. Keys must be resolvable from Credential Manager.
    #
    # Phase 7 moved the plaintext keys out of `.env` into the credential store, so
    # this used to assert "the .env migration copied them across".  That premise is
    # now gone by design: the correct invariant is that every key *resolves*, no
    # matter which source supplied it.
    migrated_keys = secrets_mgr.migrate_env_to_keyring()
    print("KEYRING_MIGRATED (from .env, may be empty):", migrated_keys)
    for name in ("GROQ_API_KEY", "DEEPGRAM_API_KEY"):
        assert secrets_mgr.get_secret(name), f"{name} not resolvable from Credential Manager"
    assert secrets_mgr.get_secret("GROQ_API_KEY").startswith("gsk_")

    # 2. Migrate legacy SQLite DB
    mig_stats = memory.migrate_legacy_db()
    print("DB_MIGRATION:", mig_stats)

    # 3. Refuse OTP / password / govt ID persistence
    for bad in ("My OTP is 482910", "My Aadhaar is 1234 5678 9012", "My password is secret 1234"):
        try:
            memory.save_memory("secret_test", bad)
            assert False, f"Should have refused: {bad}"
        except ValueError:
            pass
    print("SECRET_PERSIST_REFUSAL_OK")

    # 4. Save encrypted facts & test fastembed + sqlite-vec top-k retrieval
    f1 = memory.save_memory("favorite_music", "Lo-fi chill beats for studying", category="preference")
    f2 = memory.save_memory("laptop_model", "ASUS TUF Gaming A15 Ryzen 7", category="hardware")
    top = memory.retrieve_top_k_facts("what music do I like to study?", k=1)
    print("TOP_K_RETRIEVAL:", top)
    assert len(top) == 1 and top[0]["key"] == "favorite_music"

    # 5. Verify DB stores encrypted ciphertext (not plaintext)
    with memory._get_conn() as conn:
        row = conn.execute("SELECT value_enc FROM facts WHERE id = ?", (f1,)).fetchone()
        assert row["value_enc"].startswith("enc:") and "Lo-fi" not in row["value_enc"]
    print("COLUMN_ENCRYPTION_OK")

    # 6. Habit/correction batch learning (2+ corrections -> auto preference fact)
    memory.log_habit("open code", "open_application(code)", undone_or_corrected=True, corrected_to="Antigravity IDE")
    memory.log_habit("open code", "open_application(code)", undone_or_corrected=True, corrected_to="Antigravity IDE")
    promoted = memory.run_session_learning_batch()
    print("HABIT_PROMOTED_COUNT:", promoted)
    assert promoted >= 1

    # 7. Speech adaptation
    memory.record_speech_term("Antigravity", category="app")
    memory.record_speech_term("Antigravity", category="app")
    terms = memory.get_speech_keyterms(limit=5)
    print("SPEECH_ADAPT_TERMS:", terms)
    assert "Antigravity" in terms

    # 8. Export ("meri memory dikhao") & Hard delete ("ye bhool jao")
    exported = memory.export_memories()
    assert len(exported["facts"]) >= 2
    deleted = memory.forget_memory("Lo-fi chill beats")
    deleted2 = memory.forget_memory("ASUS TUF")
    deleted3 = memory.forget_memory("Antigravity IDE")
    print(f"FORGET_HARD_DELETE_OK: deleted={deleted + deleted2 + deleted3}")

    # 9. Scoped WorldState
    ws_media = world_state.snapshot_text("pause this song")
    assert "Brave Tabs:" not in ws_media and "Now Playing" in ws_media
    print("SCOPED_WORLDSTATE_OK")
    print("PROMPT6_ALL_OK")


def test_memory_and_security_suite() -> None:
    """Live: touches Windows Credential Manager and the real encrypted DB."""
    main()


if __name__ == "__main__":
    main()
