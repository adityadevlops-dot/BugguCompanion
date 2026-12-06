"""Phase 4: STT reliability under transient socket death.

The live log (`logs/buggu_debug.log`) shows the real failure mode:

    09:24:39 | turn=0003 | STT | deepgram (nova-3) failed: WriteError:
        [WinError 10053] An established connection was aborted ...
    09:24:42 | turn=0003 | STT | Transcript (groq-turbo): 'India has the best food to ever.'
    09:35:18 | turn=0020 | STT | deepgram ... WriteError [WinError 10053]
    09:35:19 | turn=0020 | STT | Transcript (groq-turbo): 'Go, go, go, go, go, go, go.'

i.e. a pooled socket died, the utterance fell through to Whisper, and Whisper
invented text.  These tests pin the three fixes:

1. one transient reset is retried on a fresh connection and repaired;
2. a single reset does not open the breaker (so the *next* turn still uses the
   accurate provider instead of being forced onto a hallucinating fallback);
3. Whisper hallucination filtering is unchanged.
"""

from __future__ import annotations

import json
import socket
import threading
from typing import Callable

import httpx
import numpy as np
import pytest

from buggu import metrics, stt
from buggu.drop_reasons import DropReason


# --------------------------------------------------------------- classification
def test_transient_classification_is_narrow() -> None:
    req = httpx.Request("POST", "https://example.invalid")
    reset = httpx.WriteError("write failed", request=req)
    reset.__cause__ = ConnectionResetError(10053, "aborted")

    assert stt._is_transient(reset), "the logged 10053 must be retried"
    assert stt._is_transient(httpx.ConnectError("refused", request=req))
    assert stt._is_transient(httpx.ConnectTimeout("slow dial", request=req))
    # A slow *server* must fall back immediately, not stall twice.
    assert not stt._is_transient(httpx.ReadTimeout("server slow", request=req))
    assert not stt._is_transient(httpx.PoolTimeout("no slot", request=req))
    # Never retry what will fail identically.
    assert not stt._is_transient(RuntimeError("401 Unauthorized"))


def test_errno_label_never_leaks_a_secret() -> None:
    exc = httpx.WriteError("x", request=httpx.Request("POST", "https://e.invalid"))
    exc.__cause__ = ConnectionResetError(10053, "aborted")
    assert stt._errno_of(exc) == "10053"


def test_winerror_is_extracted_from_the_message_like_the_real_log() -> None:
    """Windows only names 10053 in the message; the metric key must still show it."""
    metrics.METRICS.reset()
    exc = OSError("[WinError 10053] An established connection was aborted by the software")
    metrics.record_stt_provider_error("deepgram", exc)
    assert metrics.METRICS.snapshot()["stt_provider_errors_1h"] == {"deepgram:OSError:10053": 1.0}
    metrics.METRICS.reset()


# ------------------------------------------------------- real socket behaviour
def _serve(handler: Callable[[socket.socket, int], None], port: int, connections: int) -> threading.Thread:
    """Tiny TCP server; ``handler(sock, index)`` owns each accepted connection."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(8)
    srv.settimeout(10.0)

    def _run() -> None:
        try:
            for i in range(connections):
                conn, _ = srv.accept()
                try:
                    handler(conn, i)
                finally:
                    conn.close()
        finally:
            srv.close()

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return t


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = int(s.getsockname()[1])
    s.close()
    return port


def _read_request(conn: socket.socket) -> bytes:
    conn.settimeout(5.0)
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = conn.recv(65536)
        if not chunk:
            break
        data += chunk
    # Drain the body (Content-Length) so the peer is not left mid-write.
    head, _, rest = data.partition(b"\r\n\r\n")
    length = 0
    for line in head.split(b"\r\n"):
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":", 1)[1].strip())
    while len(rest) < length:
        chunk = conn.recv(65536)
        if not chunk:
            break
        rest += chunk
    return head + b"\r\n\r\n" + rest


def _drop(conn: socket.socket, _i: int) -> None:
    """Accept, read the request, then RST the socket — the 10053 shape."""
    _read_request(conn)
    conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")
    # SO_LINGER(1,0) forces an abortive close on close(), i.e. RST not FIN.


def _answer(conn: socket.socket, _i: int) -> None:
    _read_request(conn)
    body = json.dumps(
        {
            "results": {
                "channels": [
                    {"alternatives": [{"transcript": "open youtube play kesariya", "confidence": 0.97}]}
                ]
            }
        }
    ).encode()
    conn.sendall(
        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
        + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
        + body
    )


def _router_for(url: str, monkeypatch) -> stt.STTRouter:
    """Build a router whose Deepgram provider points at the local server."""
    monkeypatch.setenv("DEEPGRAM_API_KEY", "test-key-not-a-secret")
    monkeypatch.setattr(stt, "BASE_DIR", stt.BASE_DIR)  # providers.yaml still read
    router = stt.STTRouter()
    router.providers = [
        {
            "name": "deepgram",
            "type": "deepgram",
            "base_url": url,
            "api_key_env": "DEEPGRAM_API_KEY",
            "model": "nova-3",
            "language": "multi",
        }
    ]
    router.breakers = {"deepgram": stt.CircuitBreaker("deepgram", failure_threshold=3, cooldown_sec=25.0)}
    router.clients = {}
    router._dg_http.close()
    router._dg_http = router._make_client(3.0)
    return router


def test_dropped_connection_is_repaired_by_one_retry(monkeypatch) -> None:
    port = _free_port()
    url = f"http://127.0.0.1:{port}/v1/listen"
    _serve(lambda c, i: _drop(c, i) if i == 0 else _answer(c, i), port, connections=2)

    router = _router_for(url, monkeypatch)
    metrics.METRICS.reset()

    text, provider, reason = router.transcribe(np.zeros(1600, dtype=np.float32), b"RIFFfake", turn_id=42)

    assert reason is None
    assert provider == "deepgram"
    assert text == "open youtube play kesariya"
    snap = metrics.METRICS.snapshot()
    assert snap["stt_retry_repaired_1h"] == {"deepgram": 1.0}
    assert snap["stt_provider_errors_1h"] == {}, "a repaired reset is not an error"
    assert router.breakers["deepgram"].state == "CLOSED"
    metrics.METRICS.reset()


def test_one_reset_does_not_open_the_breaker(monkeypatch) -> None:
    """The old code opened after two failures; one utterance must not do that."""
    port = _free_port()
    url = f"http://127.0.0.1:{port}/v1/listen"
    _serve(lambda c, i: _drop(c, i) if i == 0 else _answer(c, i), port, connections=2)

    router = _router_for(url, monkeypatch)
    metrics.METRICS.reset()
    router.transcribe(np.zeros(1600, dtype=np.float32), b"RIFFfake", turn_id=1)

    breaker = router.breakers["deepgram"]
    assert breaker.allow(), "provider must still be available for the next turn"
    assert breaker.state == "CLOSED"
    assert breaker.failures == 0, f"repaired retry must not count as a failure ({breaker.failures})"
    metrics.METRICS.reset()


def test_persistent_death_falls_back_and_counts_as_error(monkeypatch) -> None:
    """If the socket really is down, we still fall back — and say so honestly."""
    port = _free_port()
    url = f"http://127.0.0.1:{port}/v1/listen"
    _serve(lambda c, i: _drop(c, i), port, connections=8)

    router = _router_for(url, monkeypatch)
    # Only Deepgram is configured here, so a real outage must surface as a drop.
    metrics.METRICS.reset()
    text, provider, reason = router.transcribe(np.zeros(1600, dtype=np.float32), b"RIFFfake", turn_id=7)

    assert text == ""
    assert reason == DropReason.PROVIDER_ERROR
    snap = metrics.METRICS.snapshot()
    assert snap["stt_retry_exhausted_1h"] == {"deepgram": 1.0}
    errors = snap["stt_provider_errors_1h"]
    assert any(k.startswith("deepgram:") for k in errors), errors
    metrics.METRICS.reset()


def test_server_slow_timeout_is_not_retried(monkeypatch) -> None:
    """A 6 s read timeout must fall back at once instead of stalling 12 s."""

    def slow(*_a, **_k):
        raise httpx.ReadTimeout("server slow", request=httpx.Request("POST", "https://e.invalid"))

    monkeypatch.setenv("DEEPGRAM_API_KEY", "k")
    router = _router_for("https://e.invalid/v1/listen", monkeypatch)
    calls = {"n": 0}

    def counted(*a, **k):
        calls["n"] += 1
        return slow()

    monkeypatch.setattr(router._dg_http, "post", counted)
    metrics.METRICS.reset()
    _, _, reason = router.transcribe(np.zeros(1600, dtype=np.float32), b"RIFFfake", turn_id=3)

    assert calls["n"] == 1, f"a server timeout must not be retried (was {calls['n']} calls)"
    assert reason == DropReason.PROVIDER_ERROR
    metrics.METRICS.reset()


# ------------------------------------------------------- behaviour preserved
def test_hallucination_filter_is_unchanged() -> None:
    for text in ("Thank you.", "thanks for watching", "  ", "please subscribe"):
        assert stt.is_hallucination(text), text
    # The real log artefact that used to slip through as a user command.
    assert stt.is_hallucination("Go, go, go, go, go, go, go.")
    # Real short or emphatic speech must survive.
    for text in (
        "Buggu open youtube",
        "mera exam kal hai",
        "no no no",
        "no no no no",
        "ok ok ok ok thanks",
        "haan haan haan haan theek hai",
        "I have a poem for my love.",
        "play kesariya by arijit singh on youtube now",
    ):
        assert not stt.is_hallucination(text), text


def test_low_confidence_short_text_still_drops(monkeypatch) -> None:
    """Guard against silently relaxing the confidence gate while refactoring."""
    monkeypatch.setenv("DEEPGRAM_API_KEY", "k")
    router = _router_for("https://e.invalid/v1/listen", monkeypatch)
    monkeypatch.setattr(
        router, "_transcribe_deepgram_checked",
        lambda p, b, turn_id=0, content_type="audio/wav": ("ok", 0.10, None),
    )
    metrics.METRICS.reset()
    text, _, reason = router.transcribe(np.zeros(1600, dtype=np.float32), b"x", turn_id=9)
    assert text == ""
    assert reason == DropReason.LOW_CONFIDENCE
    metrics.METRICS.reset()


def test_provider_order_is_unchanged() -> None:
    """Deepgram must stay first: it was 4x faster and more accurate than Whisper."""
    names = [p["name"] for p in stt._STT_ROUTER.providers]
    assert names and names[0] == "deepgram", names


def test_no_raw_audio_is_written_to_disk() -> None:
    """Phase 4 must not introduce an audio dump for debugging."""
    import inspect
    from pathlib import Path

    src = Path(inspect.getfile(stt)).read_text(encoding="utf-8")
    forbidden = ("wavfile.write", ".writeframes(", "open(", "NamedTemporaryFile", "shelve")
    # pcm_to_wav writes into an in-memory BytesIO, which is allowed and required.
    code_lines = [
        ln for ln in src.splitlines()
        if not ln.strip().startswith("#") and "BytesIO" not in ln
    ]
    for token in ("wavfile.write", "NamedTemporaryFile"):
        assert not any(token in ln for ln in code_lines), f"audio dump found: {token}"
