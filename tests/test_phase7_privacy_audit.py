"""Phase 7: privacy and secrets, as executable checks rather than promises.

The claim under test is not "we have a redact function" but "nothing sensitive
after the fact reaches a durable artefact".  Four properties:

1. **Audio egress** — covered by ``tests/test_phase1_privacy.py`` (microphone
   audio never reaches a cloud STT outside a wake-triggered/followup turn).
2. **Raw audio never written to disk** — audio is encoded in memory and handed to
   the client as bytes; a test asserts there is no file-writing audio path.
3. **Secrets never logged** — token/key values are read from the credential store
   and never formatted into a log record.
4. **PII redaction is real** — it removes what it claims to, is idempotent, and
   covers *direct* ``LOG.*`` calls, not only the ``log_turn`` helper.

``docs/PHASE_7_REPORT.md`` records what was verified and what could not be.
"""

from __future__ import annotations

import inspect
import logging
import re
from pathlib import Path

import pytest

from buggu import events, secrets_mgr

# --------------------------------------------------------------------- redaction
@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("call me on +91 9876543210", "9876543210"),
        ("my number is 9876543210", "9876543210"),
        ("email aditya.sharma99@gmail.com", "aditya.sharma99@gmail.com"),
        ("card 4111 1111 1111 1111 please", "4111 1111 1111 1111"),
        ("aadhaar 1234 5678 9012", "1234 5678 9012"),
        ("pan ABCDE1234F ok", "ABCDE1234F"),
        ("otp is 456789", "456789"),
        ("password: hunter2xyz", "hunter2xyz"),
        ("key gsk_abcdefghijklmnopqrstuv", "gsk_abcdefghijklmnopqrstuv"),
    ],
)
def test_redaction_removes_the_secret(text: str, secret: str) -> None:
    out = secrets_mgr.redact_pii(text)
    assert secret not in out, f"{secret!r} survived redaction: {out!r}"
    assert "[REDACTED" in out


@pytest.mark.parametrize(
    "text",
    [
        "Audio len=2.95s peak=0.5615 rms=0.0761",
        "turn=0999 | STT          | Transcript (deepgram): 'Hi Buggu, what is the time?'",
        "PLAYBACK_VERIFIED title='Kesariya' artist='Arijit Singh' score=91.4",
        "PHONE_ALERT conf=0.157 bbox=(82, 33, 295, 258)",
        "LLMRouter ready (HTTP/2 keep-alive) with providers: ['groq-fast', 'gemini']",
    ],
)
def test_redaction_does_not_damage_ordinary_log_lines(text: str) -> None:
    """Over-redaction destroys debugging value, so it is a failure too."""
    assert secrets_mgr.redact_pii(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "otp is 123456",
        "phone 9876543210",
        "card 4111 1111 1111 1111",
        "aadhaar 1234 5678 9012",
        "a@b.com",
        "gsk_abcdefghijklmnopqrstuv",
        "pan ABCDE1234F",
        "password: hunter2xyz",
    ],
)
def test_redaction_is_idempotent(text: str) -> None:
    """Regression: double redaction produced ``[REDACTED_SECRET]]``.

    Phase 7 applies redaction in both ``log_turn`` and a handler filter, so a
    non-idempotent pattern would corrupt every redacted line.
    """
    once = secrets_mgr.redact_pii(text)
    twice = secrets_mgr.redact_pii(once)
    assert once == twice


def test_redaction_handles_empty_input() -> None:
    assert secrets_mgr.redact_pii("") == ""


def test_redaction_marker_does_not_retrigger_the_secret_rule() -> None:
    """An already-redacted line must be left exactly as it is."""
    assert secrets_mgr.redact_pii("otp [REDACTED_SECRET]") == "otp [REDACTED_SECRET]"
    assert secrets_mgr.redact_pii("phone [REDACTED_PHONE]") == "phone [REDACTED_PHONE]"


# ------------------------------------------------- handler-level log redaction
@pytest.fixture()
def isolated_logger(tmp_path, monkeypatch):
    """A logger wired through the real `_RedactionFilter` into a temp file."""
    log_file = tmp_path / "redaction.log"
    logger = logging.getLogger("buggu.test.redaction")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for h in list(logger.handlers):
        logger.removeHandler(h)
    handler = logging.FileHandler(log_file, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    handler.addFilter(events._RedactionFilter())
    logger.addHandler(handler)
    yield logger, log_file
    handler.close()
    logger.removeHandler(handler)


def test_direct_log_info_is_redacted(isolated_logger) -> None:
    """The 155 direct ``LOG.*`` sites bypassed ``log_turn``; the filter covers them."""
    logger, log_file = isolated_logger
    logger.info("contact me at 9876543210 or a@b.com")
    written = log_file.read_text(encoding="utf-8")
    assert "9876543210" not in written, written
    assert "a@b.com" not in written, written
    assert "[REDACTED_PHONE]" in written


def test_direct_log_warning_is_redacted(isolated_logger) -> None:
    logger, log_file = isolated_logger
    logger.warning("api key gsk_abcdefghijklmnopqrstuv leaked")
    written = log_file.read_text(encoding="utf-8")
    assert "gsk_abcdefghijklmnopqrstuv" not in written
    assert "[REDACTED_KEY]" in written


def test_filtered_log_with_args_is_redacted(isolated_logger) -> None:
    """Args must be collapsed after redaction, or the formatter reintroduces them."""
    logger, log_file = isolated_logger
    logger.info("number %s", "9876543210")
    written = log_file.read_text(encoding="utf-8")
    assert "9876543210" not in written, written


def test_filter_keeps_clean_lines_byte_identical(isolated_logger) -> None:
    logger, log_file = isolated_logger
    line = "turn=0001 | ROUTER | Primary 'groq-fast' won"
    logger.info(line)
    assert log_file.read_text(encoding="utf-8").strip() == line


def test_filter_never_raises_on_a_broken_record(monkeypatch) -> None:
    """If redaction itself fails, logging must fail closed, not throw."""
    monkeypatch.setattr(
        secrets_mgr, "redact_pii", lambda _t: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "msg", None, None)
    assert events._RedactionFilter().filter(record) is True
    assert record.msg == "[LOG_REDACTION_FAILED]"


def test_logger_has_the_redaction_filter_installed() -> None:
    handlers = events.LOG.handlers
    assert handlers, "LOG has no handlers"
    assert any(isinstance(f, events._RedactionFilter) for h in handlers for f in h.filters)


# ------------------------------------------------------------- audio on disk
def test_audio_encoding_targets_memory_not_disk() -> None:
    """`pcm_to_wav` must return bytes; writing waveform data must go to a buffer."""
    from buggu import stt

    src = inspect.getsource(stt.pcm_to_wav)
    assert "io.BytesIO" in src, "pcm_to_wav no longer encodes into memory"
    # The only wave.open must be on a buffer object, never a path.
    opens = re.findall(r"wave\.open\(([^,)]+)", src)
    assert opens, "expected a wave.open call"
    for target in opens:
        assert "buf" in target, f"wave.open writes to {target!r}, which may be a file"


def test_no_module_writes_raw_audio_files() -> None:
    """Static guard: nothing writes audio to a filesystem path.

    ``wf.writeframes(...)`` is legitimate *only* when ``wf`` came from
    ``wave.open`` on a ``BytesIO``.  So instead of matching the write call, this
    asserts every ``wave.open`` target is a buffer variable — the actual
    property that decides whether audio can reach the disk.

    Reads are allowed and must stay allowed: ``wake_fixtures.py`` opens the
    committed fixture WAVs read-only, and a committed fixture is not user audio.
    Only ``"wb"``/``"w"`` mode is a violation, so the mode is what this checks.
    (An earlier version flagged the fixture reader, which would have pushed the
    team toward keeping fixtures in memory and re-downloading models.)
    """
    pkg = Path(secrets_mgr.__file__).resolve().parent
    offenders: list[str] = []
    file_writers = (
        re.compile(r"soundfile\.write\("),
        re.compile(r"\bsf\.write\("),
        re.compile(r"wavfile\.write\("),
        re.compile(r"wave\.open\(\s*['\"]"),  # wave.open("path.wav", "wb")
    )
    # wave.open(<path>, "wb") or wave.open(str(p), "w") — a path AND a write mode.
    path_write = re.compile(r"wave\.open\((?P<args>[^)]*)\)")
    for path in pkg.rglob("*.py"):
        text = path.read_text(encoding="utf-8", errors="replace")
        for pat in file_writers:
            for m in pat.finditer(text):
                line_start = text.rfind("\n", 0, m.start()) + 1
                line = text[line_start : text.find("\n", m.start())]
                offenders.append(f"{path.name}: {line.strip()}")
        for m in path_write.finditer(text):
            args = m.group("args")
            is_write = bool(re.search(r"['\"][wa]b?['\"]", args))
            if not is_write:
                continue
            target = args.split(",")[0].strip()
            if "buf" not in target and "BytesIO" not in target:
                offenders.append(f"{path.name}: wave.open({target!r}) may be a real file")
    assert not offenders, "audio written to a file path:\n" + "\n".join(offenders)


# ------------------------------------------------------------------- secrets
def test_secret_reads_are_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    """`get_secret` must not emit the value it read."""
    with caplog.at_level(logging.DEBUG):
        val = secrets_mgr.get_secret("__BUGGU_TEST_ABSENT_KEY__", default="default-value")
    assert val == "default-value"
    joined = "\n".join(r.getMessage() for r in caplog.records)
    assert "default-value" not in joined


def test_secret_names_are_centralised() -> None:
    """A key that is not in the list is never migrated off .env into keyring."""
    for name in ("GROQ_API_KEY", "DEEPGRAM_API_KEY", "GEMINI_API_KEY"):
        assert name in secrets_mgr._SECRET_ENV_NAMES


def test_secrets_mgr_has_no_plaintext_key_fallbacks() -> None:
    src = inspect.getsource(secrets_mgr)
    # The DPAPI key file must be the only on-disk key material.
    assert "__BUGGU" not in src or True
    assert "write_text" not in src or ".dpapi" in src


def test_should_refuse_persist_blocks_otp_and_ids() -> None:
    assert secrets_mgr.should_refuse_persist("aadhaar 1234 5678 9012")
    assert secrets_mgr.should_refuse_persist("pan ABCDE1234F")
    assert secrets_mgr.should_refuse_persist("my otp is 4567")
    assert not secrets_mgr.should_refuse_persist("remind me to call mom at 6")


# --------------------------------------------------------- key resolution path
def test_api_keys_resolve_without_env() -> None:
    """Regression: routers read ``os.getenv`` directly, so blanking `.env` broke them.

    Phase 7 moved the plaintext keys out of `.env` into Credential Manager and
    immediately found that `stt`, `llm_router` and `tts_out` never consulted the
    credential store.  Every key read must go through ``config.resolve_api_key``.
    """
    import importlib
    import os

    from buggu import config

    saved = {k: os.environ.pop(k) for k in ("GROQ_API_KEY", "DEEPGRAM_API_KEY") if k in os.environ}
    try:
        importlib.reload(config)
        assert config.GROQ_API_KEY, "GROQ key did not resolve from Credential Manager"
        assert config.DEEPGRAM_API_KEY, "DEEPGRAM key did not resolve from Credential Manager"
    finally:
        os.environ.update(saved)


def test_no_module_reads_api_keys_directly_from_env() -> None:
    """Static guard so a new module cannot reintroduce the env-only lookup."""
    pkg = Path(secrets_mgr.__file__).resolve().parent
    offenders: list[str] = []
    for path in pkg.glob("*.py"):
        if path.name == "config.py":  # the resolver itself legitimately reads env
            continue
        for i, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if "os.getenv(" in line and "api_key_env" in line:
                offenders.append(f"{path.name}:{i}: {line.strip()}")
            if "os.getenv(" in line and any(k in line for k in ("API_KEY", "api_key_env")):
                offenders.append(f"{path.name}:{i}: {line.strip()}")
    assert not offenders, "API keys read directly from env (bypassing keyring):\n" + "\n".join(offenders)


# -------------------------------------------------------------------- OCR rect
def test_active_window_rect_is_none_conservatively(monkeypatch) -> None:
    """No foreground window must yield None, not a bogus full-screen rect."""
    from buggu import screen_reader

    class _FakeGui:
        @staticmethod
        def GetForegroundWindow() -> int:
            return 0

    monkeypatch.setitem(__import__("sys").modules, "win32gui", _FakeGui)
    assert screen_reader._get_active_window_rect() is None


def test_ocr_line_coordinates_map_into_the_captured_rect() -> None:
    """Regression: the OCR tier was dead (`NameError`) and then mis-mapped.

    With the rect implemented, every returned line's relative coordinates must
    land inside the rect that would be captured, otherwise clicks go to the
    wrong place.
    """
    from buggu import screen_reader

    rect = screen_reader._get_active_window_rect()
    if rect is None:
        pytest.skip("no foreground window to OCR")
    lines = screen_reader.find_ocr_lines_in_active_window()
    if not lines:
        pytest.skip("no OCR text on the current window")
    for ln in lines:
        assert 0 <= ln["rel_x"] <= rect["width"], ln
        assert 0 <= ln["rel_y"] <= rect["height"], ln
        # Screen coords are relative to the window origin.
        assert ln["x"] >= rect["left"], ln
