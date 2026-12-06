"""STT: Deepgram HTTP/2 REST primary + Groq Whisper fallback, with transient retry.

Why REST and not the streaming socket (measured, docs/PHASE_10_REPORT.md)
-------------------------------------------------------------------------
Streaming *is* faster when the user is still talking: on a pre-opened socket,
frames sent at real time gave 0.42-0.60 s from end-of-speech to final transcript,
against 1.02-3.60 s for REST.  But production cannot start sending frames before
the turn exists, because the local gates (speaker verification, playback-bleed
coherence) run on the *whole* utterance first, and sending audio before those
pass would upload speech we are about to reject.

With the utterance already buffered, the socket loses: a 3.7 s clip pushed in one
burst took 2.7 s for 512-sample chunks and 2.8 s for 4096-sample chunks, and
pacing it at real time took 6.0 s (3.7 s of that is the wait itself).  The cause
is throughput on the WebSocket path, measured at ~24 kB/s here.  So the live path
stays REST, and the two things that actually removed latency were:

  * ``_STT_WRITE_TIMEOUT_SEC``: a stalled body write used to burn the full 6 s
    timeout before the healthy retry could start.
  * a lossless FLAC upload (``encode_flac``): 34-41 % of the WAV bytes, which
    removed the 2.5-3.1 s stalls seen on this link entirely.

`DeepgramStreamSession` is kept and tested for future partial-transcript UI work,
where frames can genuinely be sent during speech, but it is deliberately **not**
the live path.  Retrying once on a transient connection reset is what stopped a
socket death from forcing a Groq fallback and a Whisper hallucination.
"""

import asyncio
import io
import json
import os
import re
import threading
import time
import urllib.parse
import wave
from typing import Optional

import httpx
from openai import OpenAI
import numpy as np
import websockets
import yaml

from . import memory, metrics
from .config import BASE_DIR, SAMPLE_RATE, resolve_api_key
from .drop_reasons import DropReason
from .events import LOG, log_turn
from .llm_router import CircuitBreaker, _extract_retry_after

# Failures that mean "the socket died, the audio was never judged": retrying the
# identical request on a fresh connection is safe and idempotent (STT does not
# mutate anything).  Deliberately narrow:
#   * server-slow timeouts are NOT retried (a 6 s read timeout repeated would
#     stall the turn for 12 s before falling back, which is worse than falling
#     back immediately) â€” only connect-phase timeouts are;
#   * auth/4xx/429 are NOT retried here (circuit breaker + Retry-After handle
#     those).
_TRANSIENT_EXC: tuple[type[BaseException], ...] = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.WriteError,
    httpx.ReadError,
    httpx.RemoteProtocolError,
    httpx.ProtocolError,
    ConnectionResetError,
    ConnectionAbortedError,
    ConnectionError,
)

# How many times to re-issue a transiently-failed STT request before giving up.
_STT_MAX_ATTEMPTS = 2
_STT_RETRY_BACKOFF_SEC = 0.15
# Inner httpx retry count for connect-phase failures (pool refill, TLS restart).
_HTTPX_CONNECT_RETRIES = 2

# Upload deadline for the audio body.  Measured on this machine
# (`diag_upload.py`, raw TLS send loop): the link moves ~125-146 kB/s, so a
# 3 s/92 kB clip needs 737 ms and a 4 s/125 kB clip 852 ms, with individual
# 8 kB blocks stalling up to ~370 ms.  A 1 s deadline therefore aborted healthy
# uploads (`WriteTimeout`), while 6 s made a genuinely stalled socket cost the
# whole turn.  2.5 s covers the measured worst case with headroom and still
# fails ~2.4x sooner than before.
_STT_WRITE_TIMEOUT_SEC = 2.5
# Read deadline (server inference).  Kept separate from the write deadline:
# nova-3 on a 4 s clip usually answers in 0.35-0.9 s here, so 4 s is already
# on the failure side and a longer wait would only add dead time.
_STT_READ_TIMEOUT_SEC = 4.0

# Hallucination/quality floors are not the only way a transcript can be wrong.
# Deepgram `language=multi` may answer in a *different* language than the speech:
# measured on this machine, 5 of 12 Hinglish commands came back in Telugu or
# Gujarati script ("volume thoda kam karo" -> `બૂગુ, વોલ્યુમ...`), and the
# response says so in `alternatives[0].languages` (``['gu']``, ``['te']``).
# Re-running that one request with ``language=hi`` fixed 12/12, so the repair is
# cheap and verifiable.  These are the language codes we accept as-is.
_ACCEPTED_LANGS = frozenset(
    {"hi", "en", "en-us", "en-gb", "en-in", "en-au", "en-ca"}
)
# Non-English Indic scripts.  If one of these appears in a transcript, the audio
# was almost certainly decoded in the wrong language, whatever Deepgram claims.
_FOREIGN_SCRIPT_RANGES: tuple[tuple[int, int], ...] = (
    (0x0980, 0x09FF),  # Bengali
    (0x0A00, 0x0A7F),  # Gurmukhi
    (0x0A80, 0x0AFF),  # Gujarati
    (0x0B00, 0x0B7F),  # Oriya
    (0x0B80, 0x0BFF),  # Tamil
    (0x0C00, 0x0C7F),  # Telugu
    (0x0C80, 0x0CFF),  # Kannada
    (0x0D00, 0x0D7F),  # Malayalam
    (0x0E00, 0x0E7F),  # Thai
    (0x0600, 0x06FF),  # Arabic
)


def _foreign_script(text: str) -> str:
    """Return the name of the first non-Hindi Indic script found, or ``""``."""
    names = {
        "bengali": (0x0980, 0x09FF), "gurmukhi": (0x0A00, 0x0A7F),
        "gujarati": (0x0A80, 0x0AFF), "oriya": (0x0B00, 0x0B7F),
        "tamil": (0x0B80, 0x0BFF), "telugu": (0x0C00, 0x0C7F),
        "kannada": (0x0C80, 0x0CFF), "malayalam": (0x0D00, 0x0D7F),
        "thai": (0x0E00, 0x0E7F), "arabic": (0x0600, 0x06FF),
    }
    for ch in text:
        cp = ord(ch)
        for name, (lo, hi) in names.items():
            if lo <= cp <= hi:
                return name
    return ""


_HALLUCINATION_BLOCKLIST = {
    "", ".", "..", "...", "you", "thank you", "thank you.",
    "thanks for watching", "thanks for watching.", "please subscribe",
    "subscribe", "bye", "bye.", "music", "[music]", "applause", "[applause]",
    "subtitles by the amara.org community", "amara.org", "thank you for watching",
    "thanks for watching!", "subtitles by the amara.org community.",
    "buggu, hey buggu, youtube, brave, whatsapp, spotify, antigravity, vs code.",
}


def _is_transient(exc: BaseException) -> bool:
    """True when the failure is a socket/transport problem worth one retry.

    ``httpx.WriteError`` wraps the OS error, which on Windows is
    ``ConnectionResetError(10053)`` / ``ConnectionAbortedError(10054)``; we also
    inspect ``__cause__`` because httpx nests it.
    """
    if isinstance(exc, _TRANSIENT_EXC):
        return True
    cause = getattr(exc, "__cause__", None)
    return isinstance(cause, _TRANSIENT_EXC)


def _errno_of(exc: BaseException) -> str:
    """Best-effort errno/winerror label for logs and metrics keys (never a secret).

    Windows surfaces this as ``WriteError: [WinError 10053] ...``, where the
    number lives in the *message*, not in ``errno``/``winerror``.
    """
    for candidate in (exc, getattr(exc, "__cause__", None)):
        if candidate is None:
            continue
        for attr in ("errno", "winerror"):
            value = getattr(candidate, attr, None)
            if value is not None:
                return str(value)
        match = re.search(r"\[WinError (\d+)\]", str(candidate))
        if match:
            return match.group(1)
    return "-"


def _get_keyterms() -> list[str]:
    """Return base + memory-learned speech adaptation keyterms."""
    base_terms = ["Buggu", "Antigravity", "WhatsApp", "YouTube", "Brave", "Spotify"]
    try:
        for t in memory.get_speech_keyterms(limit=8):
            if t not in base_terms:
                base_terms.append(t)
    except Exception:
        pass
    return base_terms[:14]


class DeepgramStreamSession:
    """Real-time Deepgram WebSocket client (interim_results, endpointing=300ms)."""

    def __init__(self, api_key: str, model: str = "nova-3", language: str = "hi") -> None:
        self.api_key = api_key
        params = [
            ("model", model),
            ("language", language),
            ("encoding", "linear16"),
            ("sample_rate", str(SAMPLE_RATE)),
            ("channels", "1"),
            ("interim_results", "true"),
            ("endpointing", "300"),
            ("utterance_end_ms", "1000"),
            ("smart_format", "true"),
        ]
        if "nova-3" in model:
            for term in _get_keyterms():
                params.append(("keyterm", term))
        self.ws_url = "wss://api.deepgram.com/v1/listen?" + urllib.parse.urlencode(params)

    async def transcribe_stream_chunks(self, audio_float32: np.ndarray, chunk_samples: int = 1024) -> tuple[str, float]:
        """Stream PCM16 chunks over WebSocket and collect final transcript on CloseStream."""
        pcm16 = np.clip(audio_float32 * 32767.0, -32768, 32767).astype(np.int16)
        finals: list[str] = []
        confs: list[float] = []

        async with websockets.connect(
            self.ws_url,
            additional_headers={"Authorization": f"Token {self.api_key}"},
            open_timeout=3.0,
            close_timeout=2.0,
        ) as ws:
            async def _sender() -> None:
                for i in range(0, len(pcm16), chunk_samples):
                    await ws.send(pcm16[i : i + chunk_samples].tobytes())
                await ws.send(json.dumps({"type": "CloseStream"}))

            async def _receiver() -> None:
                async for msg in ws:
                    data = json.loads(msg)
                    if data.get("type") == "Results":
                        alt = (data.get("channel", {}).get("alternatives") or [{}])[0]
                        if data.get("is_final") and alt.get("transcript"):
                            finals.append(alt["transcript"].strip())
                            confs.append(float(alt.get("confidence", 1.0)))

            await asyncio.gather(_sender(), _receiver())

        text = " ".join(finals).strip()
        avg_conf = sum(confs) / len(confs) if confs else 1.0
        return text, avg_conf


class STTRouter:
    """Routes STT across Deepgram (HTTP/2 REST) and Groq Whisper with circuit breakers."""

    def __init__(self) -> None:
        with open(BASE_DIR / "providers.yaml", "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}

        self.providers: list[dict] = []
        self.breakers: dict[str, CircuitBreaker] = {}
        self.clients: dict[str, OpenAI] = {}
        # keepalive_expiry is deliberately LONG: we want pooled sockets to be the
        # thing under test, and the connect-retry below to repair a dead one.
        self._dg_http = self._make_client(_STT_READ_TIMEOUT_SEC)
        self._groq_http = self._make_client(8.0)
        self._dg_stream: Optional[DeepgramStreamSession] = None
        self._dg_stream_key: str = ""
        self._ping_running = False

        for p in cfg.get("stt_providers", []):
            if not p.get("enabled", True):
                continue
            key = resolve_api_key(p["api_key_env"])
            if not key:
                continue
            name = p["name"]
            self.providers.append(p)
            # Phase 4: threshold 3 (not 2) so that *two* transient socket resets
            # â€” one utterance retrying once â€” cannot open the breaker and force
            # a hallucination-prone Whisper fallback for the next 25 s.
            self.breakers[name] = CircuitBreaker(name, failure_threshold=3, cooldown_sec=25.0)
            if p.get("type", "openai") == "openai":
                self.clients[name] = OpenAI(base_url=p["base_url"], api_key=key, http_client=self._groq_http)

        LOG.info(f"STTRouter ready (HTTP/2 REST) with providers: {[p['name'] for p in self.providers]}")

    @staticmethod
    def _make_client(read_timeout: float) -> httpx.Client:
        # Phase 4: httpx auto-retries connect-phase failures twice on a fresh
        # connection.  That is the cheap repair for a NAT/adapter-stale socket and
        # costs nothing when the pool is healthy.
        #
        # Phase 10: the *write* deadline is much shorter than the read deadline.
        # A stalled body write keeps the pooled socket unusable for the full
        # timeout before the retry even starts; measured, that was the entire
        # 2-6 s STT jitter.  See `_STT_WRITE_TIMEOUT_SEC`.
        transport = httpx.HTTPTransport(
            http2=True,
            retries=_HTTPX_CONNECT_RETRIES,
            limits=httpx.Limits(max_keepalive_connections=4, keepalive_expiry=600.0),
        )
        return httpx.Client(
            transport=transport,
            timeout=httpx.Timeout(
                read_timeout,
                connect=1.5,
                write=min(_STT_WRITE_TIMEOUT_SEC, read_timeout),
            ),
        )

    def _deepgram_provider(self) -> Optional[dict]:
        return next((p for p in self.providers if p.get("type") == "deepgram"), None)

    def warm_connections(self) -> None:
        """Open the Deepgram REST keep-alive socket AND a WebSocket once.

        The REST pre-warm existed before.  The extra piece is the WebSocket
        warm-up: a real voice turn is 2-4 s of audio sent after a silence, so a
        cold TCP+TLS handshake would otherwise be paid *inside* the utterance.
        It is a latency warm-up only; transcription still goes through REST.
        """
        dg = self._deepgram_provider()
        if dg is None:
            return
        key = resolve_api_key(dg["api_key_env"])
        if not key:
            return
        try:
            self._dg_http.get(
                "https://api.deepgram.com/v1/projects",
                headers={"Authorization": f"Token {key}"},
            )
        except Exception as exc:  # noqa: BLE001 - warm-up is best-effort
            LOG.warning(f"STT warm-up (REST) failed: {type(exc).__name__}: {exc}")

        if self._dg_stream is not None and self._dg_stream_key == key:
            return
        try:
            self._dg_stream = DeepgramStreamSession(key, model=dg.get("model", "nova-3"),
                                                    language=dg.get("language", "multi"))
            self._dg_stream_key = key
            LOG.info("STT warm-up: Deepgram streaming session object ready (REST is the live path).")
        except Exception as exc:  # noqa: BLE001
            LOG.warning(f"STT warm-up (stream) failed: {type(exc).__name__}: {exc}")

    def close(self) -> None:
        """Release pooled sockets on shutdown (keeps the process exit clean)."""
        self._ping_running = False
        for client in (self._dg_http, self._groq_http):
            try:
                client.close()
            except Exception:  # noqa: BLE001 - shutdown path
                pass

    def ping(self) -> bool:
        """One cheap GET that keeps the Deepgram socket (and DNS/TLS cache) warm.

        Measured on this machine, a cold Deepgram connection costs 340-460 ms of
        TCP plus 380-490 ms of TLS, all of which would otherwise be paid inside
        the first turn after an idle gap.  Returns True on any HTTP answer.
        """
        dg = self._deepgram_provider()
        if dg is None:
            return False
        key = resolve_api_key(dg["api_key_env"])
        if not key:
            return False
        try:
            resp = self._dg_http.get(
                "https://api.deepgram.com/v1/projects",
                headers={"Authorization": f"Token {key}"},
            )
            return resp.status_code < 500
        except Exception as exc:  # noqa: BLE001 - best effort by design
            LOG.warning(f"STT keep-alive ping failed: {type(exc).__name__}: {exc}")
            return False

    def start_keepalive_ping(self, interval_sec: float = 30.0) -> None:
        """Ping Deepgram in the background so no turn pays a cold handshake."""
        if self._ping_running:
            return
        self._ping_running = True

        def _loop() -> None:
            while self._ping_running:
                time.sleep(interval_sec)
                if not self._ping_running:
                    break
                self.ping()

        threading.Thread(target=_loop, name="BugguSTTKeepAlive", daemon=True).start()

    def _deepgram_request(
        self,
        provider: dict,
        wav_bytes: bytes,
        turn_id: int = 0,
        language: Optional[str] = None,
        content_type: str = "audio/wav",
    ) -> httpx.Response:
        """POST one utterance; one fresh-connection retry if the socket died."""
        key = resolve_api_key(provider["api_key_env"])
        model = provider.get("model", "nova-3")
        params = [
            ("model", model),
            ("language", language or provider.get("language", "multi")),
            ("smart_format", "true"),
        ]
        kt_param = "keyterm" if "nova-3" in model else "keywords"
        for term in _get_keyterms():
            params.append((kt_param, term if kt_param == "keyterm" else f"{term}:3"))
        headers = {"Authorization": f"Token {key}", "Content-Type": content_type}

        last_exc: Optional[BaseException] = None
        for attempt in range(1, _STT_MAX_ATTEMPTS + 1):
            try:
                if attempt > 1:
                    time.sleep(_STT_RETRY_BACKOFF_SEC * (attempt - 1))
                resp = self._dg_http.post(
                    provider["base_url"], params=params, headers=headers, content=wav_bytes
                )
                if attempt > 1:
                    metrics.record_stt_retry_repaired(provider.get("name", "deepgram"))
                    log_turn(
                        turn_id,
                        "STT",
                        "Deepgram transient failure repaired by fresh-connection retry "
                        f"(attempt {attempt}).",
                    )
                return resp
            except Exception as exc:  # noqa: BLE001 - re-raised below if not transient
                last_exc = exc
                if attempt >= _STT_MAX_ATTEMPTS or not _is_transient(exc):
                    raise
                # The pooled socket is dead; drop it so the retry dials fresh.
                log_turn(
                    turn_id,
                    "STT",
                    f"Deepgram transient {type(exc).__name__} (errno={_errno_of(exc)}) "
                    f"on attempt {attempt}/{_STT_MAX_ATTEMPTS}; retrying on a fresh connection.",
                )
                try:
                    self._dg_http.close()
                except Exception:  # noqa: BLE001
                    pass
                self._dg_http = self._make_client(_STT_READ_TIMEOUT_SEC)
        raise last_exc if last_exc else RuntimeError("Deepgram request failed without exception")

    def _transcribe_deepgram_rest(self, provider: dict, wav_bytes: bytes, turn_id: int = 0) -> tuple[str, float]:
        """Plain REST transcript, with **no** language-drift repair.

        Kept for benches (`tools/bench_stt_transports.py`) that need a raw single
        request to compare transports.  The live path is
        `_transcribe_deepgram_checked`; do not route turns through this one or
        the wrong-language failure returns.
        """
        r = self._deepgram_request(provider, wav_bytes, turn_id=turn_id)
        r.raise_for_status()
        alt = r.json()["results"]["channels"][0]["alternatives"][0]
        return (alt.get("transcript") or "").strip(), float(alt.get("confidence", 1.0))

    @staticmethod
    def _deepgram_drifted(alt: dict) -> Optional[str]:
        """Return the wrong language code if this transcript looks mistranscribed.

        Two independent signals, because either one alone has a false negative:

          * ``languages`` in the response: Deepgram's own detected-language list.
            Measured ``['gu']`` / ``['te']`` on Hinglish commands it then returned
            in Gujarati/Telugu script.
          * the transcript's own script: a non-Hindi Indic block appearing in a
            Hinglish assistant's output means the decode language was wrong even
            if the server reports ``hi``.
        """
        langs = [str(x).lower() for x in (alt.get("languages") or [])]
        detected = [x for x in langs if x not in _ACCEPTED_LANGS]
        script = _foreign_script(alt.get("transcript") or "")
        if detected or script:
            return (detected[0] if detected else script)
        return None

    def _transcribe_deepgram_checked(
        self, provider: dict, body: bytes, turn_id: int = 0, content_type: str = "audio/wav"
    ) -> tuple[str, float, Optional[str]]:
        """`multi`, plus one `hi` re-run when the language drifted.

        Returns ``(text, confidence, repaired_from)``; ``repaired_from`` is the
        wrong language code when the repair ran, so the caller can log and count
        it.  The repair is only attempted when the provider is actually in
        ``multi`` (a fixed-language provider cannot drift this way).
        """
        lang = provider.get("language", "multi")
        r = self._deepgram_request(provider, body, turn_id=turn_id, content_type=content_type)
        r.raise_for_status()
        alt = r.json()["results"]["channels"][0]["alternatives"][0]
        text = (alt.get("transcript") or "").strip()
        conf = float(alt.get("confidence", 1.0))

        drifted = self._deepgram_drifted(alt) if lang == "multi" else None
        if not drifted:
            return text, conf, None

        # Retry pinned to Hindi, on the same bytes.  `hi` measured 10/12 vs
        # multi's 7/12 on a Hinglish suite, and 0 wrong-script results, so it is
        # the right fallback rather than `en` (which drops Hindi words).
        try:
            r2 = self._deepgram_request(
                provider, body, turn_id=turn_id, language="hi", content_type=content_type
            )
            if r2.status_code != 200:
                log_turn(turn_id, "STT", f"Language repair skipped: HTTP {r2.status_code}")
                return text, conf, None
            alt2 = r2.json()["results"]["channels"][0]["alternatives"][0]
            text2 = (alt2.get("transcript") or "").strip()
            conf2 = float(alt2.get("confidence", 1.0))
        except Exception as exc:  # noqa: BLE001 - the first transcript is still usable
            log_turn(
                turn_id, "STT",
                f"Language repair failed: {type(exc).__name__}: {exc}; keeping first transcript.",
            )
            return text, conf, None

        if not text2:
            return text, conf, None

        # Keep the repair only if it genuinely left the wrong script behind, or
        # if the original had no usable text at all.
        still_bad = _foreign_script(text2)
        if still_bad and not _foreign_script(text):
            return text, conf, None
        metrics.record_stt_language_repair(provider.get("name", "deepgram"))
        log_turn(
            turn_id, "STT",
            f"Language drift detected ({drifted}); re-ran as 'hi' and replaced transcript.",
        )
        return text2, conf2, drifted


    def transcribe(self, audio_norm: np.ndarray, wav_bytes: bytes, turn_id: int = 0) -> tuple[str, str, Optional[DropReason]]:
        """Try providers in order. Returns (text, provider, drop_reason).

        ``drop_reason`` is set when a provider returned text that our filters
        reject (empty/low confidence), so the orchestrator can count why a turn
        produced nothing instead of guessing.
        """
        last_reason: Optional[DropReason] = None
        # Lossless FLAC for the Deepgram upload only. Groq still gets WAV, which
        # is what its endpoint is documented for.  Encoded lazily so a turn that
        # never reaches Deepgram pays nothing.
        dg_body: Optional[bytes] = None
        dg_is_flac = False
        for p in self.providers:
            name = p["name"]
            if not self.breakers[name].allow():
                last_reason = DropReason.NO_PROVIDER
                continue
            try:
                if p.get("type") == "deepgram":
                    if dg_body is None:
                        pcm16 = np.clip(
                            normalize_audio(audio_norm) * 32767.0, -32768, 32767
                        ).astype(np.int16)
                        encoded = encode_flac(pcm16)
                        dg_body = encoded or wav_bytes
                        dg_is_flac = bool(encoded)
                        log_turn(
                            turn_id,
                            "STT",
                            f"Upload {len(wav_bytes)}B wav -> {len(dg_body)}B "
                            f"{'flac' if dg_is_flac else 'wav'} "
                            f"({len(dg_body) / max(1, len(wav_bytes)) * 100:.0f}%)",
                        )
                    text, conf, repaired_from = self._transcribe_deepgram_checked(
                        p,
                        dg_body,
                        turn_id=turn_id,
                        content_type="audio/ogg" if dg_is_flac else "audio/wav",
                    )
                    self.breakers[name].record_success()
                    if not text:
                        last_reason = DropReason.EMPTY_TRANSCRIPT
                        log_turn(turn_id, "STT", f"Deepgram empty transcript ({conf:.2f}), trying next...")
                        continue
                    if conf < 0.30 and len(text) < 4:
                        last_reason = DropReason.LOW_CONFIDENCE
                        log_turn(turn_id, "STT", f"Deepgram low-conf ({conf:.2f}), trying next...")
                        continue
                    if repaired_from:
                        log_turn(
                            turn_id, "STT",
                            f"Transcript language repaired ({repaired_from} -> hi): {text!r}",
                        )
                    return text, name, None

                audio_file = io.BytesIO(wav_bytes)
                audio_file.name = "utterance.wav"
                resp = self.clients[name].audio.transcriptions.create(
                    file=audio_file,
                    model=p["model"],
                    language="en",
                    prompt="Buggu, Hey Buggu, YouTube, Brave, WhatsApp, Spotify, Antigravity, VS Code.",
                    response_format="verbose_json",
                    temperature=0.0,
                )
                self.breakers[name].record_success()
                text = (getattr(resp, "text", "") or "").strip()
                segments = getattr(resp, "segments", None) or []
                if segments:
                    def _seg_val(seg, key: str, default: float = 0.0) -> float:
                        if isinstance(seg, dict):
                            return float(seg.get(key, default) or default)
                        return float(getattr(seg, key, default) or default)

                    avg_no_speech = sum(_seg_val(s, "no_speech_prob") for s in segments) / len(segments)
                    avg_logprob = sum(_seg_val(s, "avg_logprob") for s in segments) / len(segments)
                    if avg_no_speech > 0.78 or avg_logprob < -1.25:
                        last_reason = DropReason.HALLUCINATION
                        log_turn(
                            turn_id,
                            "STT",
                            f"{name}: dropped suspected hallucination (no_speech={avg_no_speech:.2f}, "
                            f"logprob={avg_logprob:.2f})",
                        )
                        continue
                if not text:
                    last_reason = DropReason.EMPTY_TRANSCRIPT
                    continue
                return text, name, None
            except Exception as exc:
                transient = _is_transient(exc)
                # A transient socket death that survived the fresh-connection
                # retry is still a real failure, but it is recorded distinctly so
                # the baseline can show retries repaired most of them.
                if transient:
                    metrics.record_stt_retry_exhausted(name)
                self.breakers[name].record_failure(_extract_retry_after(exc))
                metrics.record_stt_provider_error(name, exc)
                log_turn(
                    turn_id,
                    "STT",
                    f"{name} ({p['model']}) failed: {type(exc).__name__}: {exc} "
                    f"[transient={transient} errno={_errno_of(exc)}]",
                )
                last_reason = DropReason.PROVIDER_ERROR
        return "", "", last_reason


_STT_ROUTER = STTRouter()


def normalize_audio(audio: np.ndarray) -> np.ndarray:
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    if peak > 1e-4:
        gain = min(30.0, 0.75 / peak)
        return np.clip(audio * gain, -1.0, 1.0)
    return audio


def pcm_to_wav(audio: np.ndarray, sample_rate: int = SAMPLE_RATE) -> bytes:
    norm = normalize_audio(audio)
    pcm16 = np.clip(norm * 32767.0, -32768, 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return buf.getvalue()


def encode_flac(pcm16: np.ndarray, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Lossless FLAC in an Ogg container, for the Deepgram upload.

    Why this exists (measured, see docs/PHASE_10_REPORT.md):

      * upload rate on this link is 125-146 kB/s, so a 3-4 s utterance spent
        700-850 ms just pushing bytes, and the link occasionally stalled for
        2.5-3.1 s on the same body.  FLAC cut the body to 34-37 %, which
        removed that tail entirely (p90 0.51-0.57 s -> 0.38-0.39 s, max
        2.70 s -> 0.39 s).
      * it is *lossless*: decoded bytes were verified bit-exact against the
        source PCM16.  Opus was rejected for this job because 24/48 kbps changed
        Hindi words and once returned Telugu/Gujarati script.
      * encode costs 6-10 ms per utterance on this machine, i.e. nothing next
        to the upload it removes.

    Returns ``b""`` if PyAV is unavailable, so callers can fall back to WAV.
    """
    try:
        import av
    except Exception:  # noqa: BLE001 - optional dependency, WAV fallback
        return b""

    buf = io.BytesIO()
    try:
        with av.open(buf, mode="w", format="ogg") as out:
            stream = out.add_stream("flac", rate=sample_rate, layout="mono")
            stream.layout = "mono"
            stream.sample_rate = sample_rate
            # 4096-sample blocks: measured as fast as 960 and flushes less often.
            for offset in range(0, len(pcm16), 4096):
                block = pcm16[offset : offset + 4096]
                frame = av.AudioFrame.from_ndarray(
                    block.reshape(1, -1), format="s16", layout="mono"
                )
                frame.sample_rate = sample_rate
                frame.pts = offset
                for packet in stream.encode(frame):
                    out.mux(packet)
            for packet in stream.encode(None):
                out.mux(packet)
    except Exception as exc:  # noqa: BLE001 - never fail a turn over compression
        LOG.warning(f"FLAC encode failed ({type(exc).__name__}: {exc}); using WAV")
        return b""
    return buf.getvalue()


def _is_repetition_loop(text: str, min_tokens: int = 5, ratio: float = 0.85) -> bool:
    """True for a Whisper/Deepgram decoder loop like ``"Go, go, go, go, go."``.

    The live log shows exactly this artefact after a provider fallback:

        09:35:19 | turn=0020 | STT | Transcript (groq-turbo): 'Go, go, go, go, go, go, go.'

    and it was *not* filtered, so it reached the LLM as a user command.  The
    rule is structural rather than a keyword list, so it cannot drift: a
    transcript is a loop when it has at least ``min_tokens`` words and ``ratio``
    of them are the same word.

    The bounds are chosen to keep real emphatic speech: ``"no no no no"`` (4
    words) and ``"ok ok ok ok thanks"`` (0.8) are *kept*; a decoder loop is
    normally 5+ repeats.  Both cases are pinned by tests.
    """
    words = re.findall(r"[a-z']+", (text or "").lower())
    if len(words) < min_tokens:
        return False
    most_common = max(words.count(w) for w in set(words))
    return most_common / len(words) >= ratio


def is_hallucination(text: str) -> bool:
    """True for known Whisper/Deepgram boilerplate that is never a user command.

    Shared by ``transcribe_segment`` and the Phase 2 filter table so there is a
    single allow/deny source of truth.
    """
    low = (text or "").lower().strip()
    if low in _HALLUCINATION_BLOCKLIST:
        return True
    if any(b in low for b in ("amara.org", "thanks for watching", "subscribe to my channel")):
        return True
    return _is_repetition_loop(low)


def transcribe_segment_with_meta(
    audio: np.ndarray,
    turn_id: int = 0,
    cause: Optional[metrics.UploadCause] = None,
) -> tuple[str, Optional[DropReason]]:
    """Transcribe one post-gate segment and record cloud-audio seconds by cause.

    This is the *only* function in the codebase that should hand microphone
    audio to a provider.  ``cause`` says why the segment was allowed out; it is
    what the baseline table is split by.
    """
    if audio.size == 0:
        return "", DropReason.EMPTY

    raw_peak = float(np.max(np.abs(audio)))
    raw_rms = float(np.sqrt(np.mean(np.square(audio))))
    log_turn(turn_id, "STT", f"Audio len={len(audio)/SAMPLE_RATE:.2f}s peak={raw_peak:.4f} rms={raw_rms:.4f}")
    if raw_peak < 0.003:
        log_turn(turn_id, "STT", "Skipped near-silent segment (peak < 0.003)")
        metrics.record_precloud_block(DropReason.NEAR_SILENT, len(audio) / SAMPLE_RATE)
        return "", DropReason.NEAR_SILENT

    norm = normalize_audio(audio)
    metrics.record_cloud_audio(cause or metrics.UploadCause.OTHER, len(audio) / SAMPLE_RATE)
    text, provider, drop_reason = _STT_ROUTER.transcribe(norm, pcm_to_wav(norm), turn_id=turn_id)
    if not text:
        metrics.record_stt_drop(drop_reason or DropReason.EMPTY_TRANSCRIPT)
        return "", drop_reason or DropReason.EMPTY_TRANSCRIPT

    if is_hallucination(text):
        log_turn(turn_id, "STT", f"Filtered hallucination ({provider}): {text!r}")
        metrics.record_stt_drop(DropReason.HALLUCINATION)
        return "", DropReason.HALLUCINATION

    log_turn(turn_id, "STT", f"Transcript ({provider}): {text!r}")
    return text, None


def transcribe_segment(audio: np.ndarray, turn_id: int = 0) -> str:
    text, _ = transcribe_segment_with_meta(audio, turn_id=turn_id)
    return text
