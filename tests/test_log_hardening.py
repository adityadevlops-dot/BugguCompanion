"""Log hardening: detection, masking, and retention.

The keys in this file are fake but *realistically shaped*, because the previous
redaction rule only knew ``gsk_``/``AIza``/``sk-`` and silently missed the four
prefixes the newer providers use. A test with a placeholder like ``KEY`` would
have passed against the broken rule too.

None of these is a real credential: ``gsk_`` values are arbitrary letters,
``AIza`` values do not decode to a project, the JWT is a well-known example
token, and the 40-hex value is a random digest.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from buggu import housekeeping, log_hygiene, secrets_mgr

# (input, the substring that must be gone)
#
# The OpenRouter value is assembled from adjacent literals on purpose. It is a
# fake key, but it was shaped exactly like a real one (the OpenRouter prefix plus
# 64 hex characters), and GitHub's push protection refuses any commit containing a
# string in that shape. Assembling it at runtime keeps the fixture realistic for
# the regex while keeping a real-looking credential out of the repository.
_FAKE_OPENROUTER = "sk-or-" "v1-" "2f8c1b0a9e7d6c5b4a39281706f5e4d3c2b1a09f8e7d6c5b4a39281706f5e4d3"

FAKE_KEYS = [
    ("groq key gsk_A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8", "gsk_A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"),
    ("gemini AIzaSyD-9tSrke72PouQMnMX-a7eZSW0jkFMBWY_8K4", "AIzaSyD-9tSrke72PouQMnMX-a7eZSW0jkFMBWY_8K4"),
    (f"openrouter {_FAKE_OPENROUTER}", _FAKE_OPENROUTER),
    ("cerebras csk-9f8e7d6c5b4a39281706f5e4d3c2b1a09f8e7d6c5b4a3928", "csk-9f8e7d6c5b4a39281706f5e4d3c2b1a09f8e7d6c5b4a3928"),
    ("openai sk-proj-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789", "sk-proj-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"),
    ("deepgram 3f786850e387550fdab836ed7e6dc881de23001b", "3f786850e387550fdab836ed7e6dc881de23001b"),
    ("jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U", "eyJhbGciOiJIUzI1NiJ9"),
]


@pytest.mark.parametrize(("text", "secret"), FAKE_KEYS)
def test_redaction_covers_every_provider_prefix(text: str, secret: str) -> None:
    out = secrets_mgr.redact_pii(text)
    assert secret not in out, f"{secret!r} survived redaction: {out!r}"
    assert "[REDACTED_KEY]" in out


@pytest.mark.parametrize(("text", "secret"), FAKE_KEYS)
def test_redaction_stays_idempotent_on_new_prefixes(text: str, secret: str) -> None:
    once = secrets_mgr.redact_pii(text)
    twice = secrets_mgr.redact_pii(once)
    assert once == twice


@pytest.mark.parametrize(
    "line",
    [
        "LLMRouter ready (HTTP/2 keep-alive) with providers: ['groq-fast', 'gemini']",
        "turn=0001 | ROUTER       | Primary 'groq-fast' won",
        "model loaded from vosk-model-small-en-us-0.15",
        "PLAYBACK_VERIFIED title='Kesariya' artist='Arijit Singh' score=91.4",
        "commit 06d8a67 baseline after 11 phases (0-10)",
    ],
)
def test_new_rules_do_not_damage_ordinary_lines(line: str) -> None:
    assert secrets_mgr.redact_pii(line) == line


def test_vosk_model_name_is_not_mistaken_for_a_sk_key() -> None:
    """Regression: ``vosk-model-…`` contains ``sk-`` and the naive rule ate it."""
    line = "Wake gate (vosk): offline keyword model loaded from vosk-model-small-en-us-0.15."
    assert secrets_mgr.redact_pii(line) == line


def test_contextual_key_with_unknown_prefix_is_redacted() -> None:
    out = secrets_mgr.redact_pii("calling with api_key=zzzz1111yyyy2222xxxx3333")
    assert "zzzz1111yyyy2222xxxx3333" not in out
    assert "[REDACTED_SECRET]" in out


# ------------------------------------------------------------------- scanning
def test_scan_counts_prefixes_and_phone_without_revealing_them() -> None:
    text = "\n".join(
        [
            "key gsk_A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8 here",
            "call +91 9876543210 now",
            "second call 9123456780 too",
        ]
    )
    report = log_hygiene.scan_text(text, {})
    assert report.prefix["groq"] == 1
    assert report.phone == 2
    # The report must not carry the value itself anywhere printable.
    assert "gsk_A1b2" not in repr(report)


def test_exact_secret_is_found_even_with_an_unknown_shape() -> None:
    """The layer that matters: a key with no recognisable prefix."""
    store = {"SOME_NEW_PROVIDER": "totally-opaque-value-1234567890"}
    report = log_hygiene.scan_text("here it is: totally-opaque-value-1234567890", store)
    assert report.exact == {"SOME_NEW_PROVIDER": 1}


def test_exact_and_prefix_are_not_double_counted() -> None:
    value = "gsk_A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    store = {"GROQ_API_KEY": value}
    report = log_hygiene.scan_text(f"leak {value}", store)
    assert report.exact == {"GROQ_API_KEY": 1}
    assert "groq" not in report.prefix, "the same key must not also be counted by prefix"


def test_hash_shaped_lines_do_not_count_as_deepgram_keys() -> None:
    report = log_hygiene.scan_text("commit=3f786850e387550fdab836ed7e6dc881de23001b", {})
    assert "deepgram-hex?" not in report.prefix


def test_unlabelled_hex_is_flagged_but_not_blocking() -> None:
    report = log_hygiene.scan_text("value 3f786850e387550fdab836ed7e6dc881de23001b", {})
    assert report.prefix.get("deepgram-hex?") == 1
    # Ambiguous, so it must not stop a rewrite, but it is still reported.
    assert report.blocking_hits == 0


def test_transcripts_are_split_into_wake_and_non_wake() -> None:
    text = "\n".join(
        [
            "turn=1 | STT | Transcript (deepgram): 'Hi Buggu, what is the time?'",
            "turn=2 | STT | Transcript (groq-turbo): 'mera naam rahul hai'",
            "Wake gate: heard the wake word in 'hey buggu' (312 ms).",
        ]
    )
    report = log_hygiene.scan_text(text, {})
    assert report.transcripts_total == 3
    assert report.transcripts_non_wake == 1


def test_log_files_includes_rotations(tmp_path: Path) -> None:
    for name in ("buggu_debug.log", "buggu_debug.log.1", "buggu_debug.log.2", "metrics_latest.json"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    (tmp_path / "unrelated.txt").write_text("x", encoding="utf-8")
    names = {p.name for p in log_hygiene.log_files(tmp_path)}
    assert "buggu_debug.log.1" in names
    assert "unrelated.txt" not in names


def test_load_known_secrets_skips_short_values() -> None:
    store = {"GROQ_API_KEY": "short", "DEEPGRAM_API_KEY": "a" * 40}
    found = log_hygiene.load_known_secrets(lambda name: store.get(name, ""))
    assert "GROQ_API_KEY" not in found
    assert found["DEEPGRAM_API_KEY"] == "a" * 40


# -------------------------------------------------------------------- masking
def test_mask_rewrites_every_class_and_keeps_metadata() -> None:
    text = "\n".join(
        [
            "12:00:01 | INFO | key gsk_A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8",
            "12:00:02 | INFO | call +91 9876543210",
            "12:00:03 | INFO | turn=1 | STT | Transcript (deepgram): 'mera naam rahul hai'",
            "12:00:04 | INFO | turn=2 | STT | Transcript (deepgram): 'Hi Buggu, what is the time?'",
        ]
    )
    out = log_hygiene.mask_text(text, {})
    assert "gsk_A1b2" not in out
    assert "9876543210" not in out
    assert "rahul" not in out
    # The wake-word line is left readable; it is what the gate is supposed to see.
    assert "Hi Buggu, what is the time?" in out
    # Metadata survives so the log is still useful.
    assert out.startswith("12:00:01 | INFO | key [REDACTED_KEY]")


def test_rewrite_is_atomic_and_keeps_a_backup(tmp_path: Path) -> None:
    target = tmp_path / "buggu_debug.log"
    original = "key gsk_A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8\nphone 9876543210\n"
    target.write_text(original, encoding="utf-8")

    changed, after = log_hygiene.rewrite_file(target, {})
    assert changed is True
    assert after.blocking_hits == 0
    assert "gsk_A1b2" not in target.read_text(encoding="utf-8")
    assert (tmp_path / "buggu_debug.log.bak").read_text(encoding="utf-8") == original


def test_rewrite_refuses_when_a_secret_survives(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "buggu_debug.log"
    original = "gsk_A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8\n"
    target.write_text(original, encoding="utf-8")

    # Simulate a masking bug: the mask leaves the text unchanged.
    monkeypatch.setattr(log_hygiene, "mask_text", lambda text, secrets=None: text)
    changed, after = log_hygiene.rewrite_file(target, {})
    assert changed is False
    assert after.secret_hits >= 1
    assert target.read_text(encoding="utf-8") == original, "a dirty file must not be rewritten"


def test_rewrite_is_a_noop_on_a_clean_file(tmp_path: Path) -> None:
    target = tmp_path / "buggu_debug.log"
    target.write_text("12:00:01 | INFO | nothing here\n", encoding="utf-8")
    changed, _ = log_hygiene.rewrite_file(target, {})
    assert changed is False
    assert not (tmp_path / "buggu_debug.log.bak").exists()


# ------------------------------------------------------------------ retention
def _make_old(path: Path, age_days: float) -> None:
    path.write_text("x\n", encoding="utf-8")
    stamp = time.time() - age_days * 86400
    os.utime(path, (stamp, stamp))


def test_retention_finds_only_old_buggu_logs(tmp_path: Path) -> None:
    _make_old(tmp_path / "buggu_debug.log", 30)
    _make_old(tmp_path / "buggu_debug.log.1", 30)
    _make_old(tmp_path / "metrics_latest.json", 30)
    _make_old(tmp_path / "recent.log", 1)
    _make_old(tmp_path / "someone_elses.txt", 90)

    names = {c.path.name for c in housekeeping.find_log_candidates(tmp_path, days=7)}
    assert "buggu_debug.log" in names
    assert "buggu_debug.log.1" in names
    assert "metrics_latest.json" in names
    assert "recent.log" not in names
    assert "someone_elses.txt" not in names


def test_retention_never_offers_the_database_or_models(tmp_path: Path) -> None:
    (tmp_path / "models").mkdir()
    _make_old(tmp_path / "models" / "silero_vad.onnx", 400)
    _make_old(tmp_path / "buggu_memory.db", 400)
    _make_old(tmp_path / ".db_key.dpapi", 400)

    assert housekeeping.find_log_candidates(tmp_path, days=7) == []


def test_retention_refuses_a_path_that_escapes_the_data_dir(tmp_path: Path) -> None:
    """The containment guard, tested directly.

    Windows refuses symlink creation without developer mode/admin, so the
    end-to-end version of this test skips on many machines. The guard itself
    still has to be verified, so it is called with a path that is trivially
    outside the root.
    """
    data = tmp_path / "data"
    data.mkdir()
    outside = tmp_path / "outside" / "buggu_debug.log"
    outside.parent.mkdir()
    outside.write_text("secret\n", encoding="utf-8")

    with pytest.raises(housekeeping.RetentionError):
        housekeeping._assert_contained(outside, data.resolve())

    inside = data / "buggu_debug.log"
    inside.write_text("ok\n", encoding="utf-8")
    assert housekeeping._assert_contained(inside, data.resolve()) == inside.resolve()


def test_retention_refuses_a_symlink_that_leaves_the_data_dir(tmp_path: Path) -> None:
    outside = tmp_path.parent / "outside_target"
    outside.mkdir(exist_ok=True)
    victim = outside / "buggu_debug.log"
    victim.write_text("secret\n", encoding="utf-8")

    data = tmp_path / "data"
    data.mkdir()
    link = data / "buggu_debug.log"
    try:
        link.symlink_to(victim)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation not permitted on this machine")

    with pytest.raises(housekeeping.RetentionError):
        housekeeping.find_log_candidates(data, days=7)


def test_prune_is_dry_run_by_default(tmp_path: Path) -> None:
    old = tmp_path / "buggu_debug.log"
    _make_old(old, 30)
    deleted, failed = housekeeping.prune_logs(tmp_path, days=7)
    assert failed == []
    assert deleted and old.exists(), "dry run must not delete"


def test_prune_apply_deletes_expired_logs_only(tmp_path: Path) -> None:
    old = tmp_path / "buggu_debug.log"
    fresh = tmp_path / "buggu_debug.log.1"
    _make_old(old, 30)
    _make_old(fresh, 1)

    deleted, failed = housekeeping.prune_logs(tmp_path, days=7, dry_run=False)
    assert failed == []
    assert not old.exists()
    assert fresh.exists()


def test_retention_days_defaults_to_seven_and_ignores_nonsense(monkeypatch) -> None:
    monkeypatch.delenv("BUGGU_LOG_RETENTION_DAYS", raising=False)
    assert housekeeping.retention_days() == 7
    monkeypatch.setenv("BUGGU_LOG_RETENTION_DAYS", "30")
    assert housekeeping.retention_days() == 30
    monkeypatch.setenv("BUGGU_LOG_RETENTION_DAYS", "not-a-number")
    assert housekeeping.retention_days() == 7
    monkeypatch.setenv("BUGGU_LOG_RETENTION_DAYS", "0")
    assert housekeeping.retention_days() == 7, "zero would delete today's log"
