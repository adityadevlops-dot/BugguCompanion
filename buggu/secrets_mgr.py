"""Secrets & Privacy: Windows Credential Manager (keyring), DPAPI Fernet DB encryption, PII redaction."""

import base64
import os
import re
from pathlib import Path

from cryptography.fernet import Fernet
import keyring
import win32crypt

from .config import BASE_DIR, DATA_DIR

_KEYRING_SERVICE = "BugguAI"
_DPAPI_KEY_FILE = DATA_DIR / ".db_key.dpapi"
_SECRET_ENV_NAMES = (
    "GROQ_API_KEY",
    "DEEPGRAM_API_KEY",
    "GEMINI_API_KEY",
    "PICOVOICE_ACCESS_KEY",
    "CEREBRAS_API_KEY",
    "OPENROUTER_API_KEY",
    "YOUTUBE_API_KEY",
)

_FERNET: Fernet | None = None

# A 40-character lowercase hex run is the shape of a Deepgram v1 key, and also
# the shape of a git object id. It is masked unless the same line labels it as a
# hash, so a key pasted into a log is caught without corrupting build ids and
# commit references that people need when reading a log.
_HASH_CONTEXT = re.compile(r"(?i)\b(?:hash|sha1?|sha256|commit|revision|rev|build|digest|etag)\b")
_HEX40 = re.compile(r"(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])")


def _mask_bare_hex_keys(text: str) -> str:
    """Mask 40-hex key material, leaving hash-labelled lines alone."""
    if not text:
        return text
    if not _HEX40.search(text):
        return text
    out: list[str] = []
    for line in text.splitlines(keepends=True):
        if not _HASH_CONTEXT.search(line):
            line = _HEX40.sub("[REDACTED_KEY]", line)
        out.append(line)
    return "".join(out)


def migrate_env_to_keyring() -> list[str]:
    """Move non-empty API keys from .env/env into Windows Credential Manager."""
    migrated: list[str] = []
    for name in _SECRET_ENV_NAMES:
        val = os.getenv(name, "").strip()
        if val:
            keyring.set_password(_KEYRING_SERVICE, name, val)
            migrated.append(name)
    return migrated


def get_secret(name: str, default: str = "") -> str:
    """Read API key from Windows Credential Manager first, falling back to env."""
    try:
        val = keyring.get_password(_KEYRING_SERVICE, name)
        if val:
            return val.strip()
    except Exception:
        pass
    return os.getenv(name, default).strip()


def set_secret(name: str, value: str) -> None:
    """Store secret in Windows Credential Manager (never in .env or logs)."""
    keyring.set_password(_KEYRING_SERVICE, name, value.strip())


def delete_secret(name: str) -> None:
    """Remove secret from Windows Credential Manager if present."""
    try:
        keyring.delete_password(_KEYRING_SERVICE, name)
    except Exception:
        pass


def _get_fernet() -> Fernet:
    global _FERNET
    if _FERNET is not None:
        return _FERNET

    if _DPAPI_KEY_FILE.exists():
        protected = _DPAPI_KEY_FILE.read_bytes()
        _, raw_key = win32crypt.CryptUnprotectData(protected, None, None, None, 0)
    else:
        raw_key = Fernet.generate_key()
        protected = win32crypt.CryptProtectData(raw_key, "BugguDBKey", None, None, None, 0)
        _DPAPI_KEY_FILE.write_bytes(protected)

    _FERNET = Fernet(raw_key)
    return _FERNET


def encrypt_col(plaintext: str) -> str:
    if not plaintext:
        return ""
    if plaintext.startswith("enc:"):
        return plaintext
    token = _get_fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")
    return f"enc:{token}"


def decrypt_col(stored: str) -> str:
    if not stored:
        return ""
    if not stored.startswith("enc:"):
        return stored
    try:
        return _get_fernet().decrypt(stored[4:].encode("ascii")).decode("utf-8")
    except Exception:
        return ""


def redact_pii(text: str) -> str:
    """Redact phones, emails, OTPs, card numbers, API keys, and Aadhaar/PAN-like IDs.

    Idempotent: applying it twice gives the same result as applying it once, so it
    is safe to call inside both ``log_turn`` and a logging handler filter (Phase 7
    does exactly that).  Without the ``(?!\\[REDACTED)`` guard the secret pattern
    matched its own replacement marker and produced ``[REDACTED_SECRET]]``.
    """
    if not text:
        return ""
    out = re.sub(r"\b(?:\d[ -]*?){13,19}\b", "[REDACTED_CARD]", text)
    out = re.sub(r"\b\d{4}\s?\d{4}\s?\d{4}\b", "[REDACTED_GOV_ID]", out)
    out = re.sub(r"\b[A-Z]{5}\d{4}[A-Z]\b", "[REDACTED_GOV_ID]", out)
    out = re.sub(
        r"(?i)\b(otp|pin|cvv|password|passcode|code)\s*[:\-is]*\s*(?!\[REDACTED)\S{4,16}",
        r"\1 [REDACTED_SECRET]",
        out,
    )
    out = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[REDACTED_EMAIL]", out)
    # Secret-shaped tokens. Order: specific prefixes first, generic shapes last,
    # and every one is guarded so a second pass cannot eat its own marker.
    #   gsk_…            Groq
    #   AIza…            Google/Gemini
    #   sk-or-…          OpenRouter      (must precede the generic sk- rule)
    #   csk-…            Cerebras
    #   sk-…             OpenAI-style
    #   eyJ….….…         JWT (Deepgram and others hand these out)
    # ``(?!\[REDACTED`` keeps re-application idempotent.
    out = re.sub(
        r"(?<![A-Za-z0-9])(?:gsk_|AIza|sk-or-|csk-|sk-)(?!\[REDACTED)[A-Za-z0-9_\-]{16,}",
        "[REDACTED_KEY]",
        out,
    )
    out = re.sub(
        r"(?<![A-Za-z0-9])eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",
        "[REDACTED_KEY]",
        out,
    )
    out = _mask_bare_hex_keys(out)
    out = re.sub(r"(?<!\d)(?:\+91[\-\s]?)?[6-9]\d{9}(?!\d)", "[REDACTED_PHONE]", out)
    # ``api_key=<value>`` / ``Bearer <value>``: the last resort for a key whose
    # prefix we have never seen. Bounded to 200 chars so it cannot swallow a
    # whole line when the "key" is really prose.
    out = re.sub(
        r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|"
        r"client[_-]?secret|authorization|bearer)(\s*[:=]?\s*)(?!\[REDACTED)[A-Za-z0-9_\-\.]{16,200}",
        r"\1\2[REDACTED_SECRET]",
        out,
    )
    return out


def should_refuse_persist(text: str) -> bool:
    """Return True if text contains OTPs, passwords, or government ID numbers that must NEVER be persisted."""
    low = text.lower()
    if re.search(r"\b(otp|password|passcode|pin|aadhaar|aadhar|pan card|passport)\b", low):
        if re.search(r"\d{4,}", text):
            return True
    if re.search(r"\b\d{4}\s?\d{4}\s?\d{4}\b", text):  # Aadhaar-like
        return True
    if re.search(r"\b[A-Z]{5}\d{4}[A-Z]\b", text):  # PAN-like
        return True
    return False
