"""Multi-provider OpenAI-compatible LLMRouter: HTTP/2 keep-alive, 1.2s safe hedging, idempotency."""

import concurrent.futures
import json
import os
import threading
import time
from typing import Any, Optional

import httpx
from openai import OpenAI
from pydantic import BaseModel, Field, ValidationError
import yaml

from .config import BASE_DIR, resolve_api_key
from .events import LOG, log_turn


class CircuitBreaker:
    """Per-provider circuit breaker with Retry-After support."""

    def __init__(self, name: str, failure_threshold: int = 2, cooldown_sec: float = 30.0) -> None:
        self.name = name
        self.failure_threshold = failure_threshold
        self.cooldown_sec = cooldown_sec
        self._lock = threading.Lock()
        self.failures = 0
        self.state = "CLOSED"
        self.opened_until = 0.0

    def allow(self) -> bool:
        with self._lock:
            if self.state == "CLOSED":
                return True
            if self.state == "OPEN":
                if time.monotonic() >= self.opened_until:
                    self.state = "HALF_OPEN"
                    return True
                return False
            return True

    def record_success(self) -> None:
        with self._lock:
            self.failures = 0
            self.state = "CLOSED"
            self.opened_until = 0.0

    def record_failure(self, retry_after: Optional[float] = None) -> None:
        with self._lock:
            self.failures += 1
            if self.failures >= self.failure_threshold or retry_after is not None:
                wait = min(20.0, max(1.0, float(retry_after))) if retry_after is not None else self.cooldown_sec
                self.state = "OPEN"
                self.opened_until = time.monotonic() + wait
                LOG.warning(f"CIRCUIT OPEN for {self.name} for {wait:.1f}s (failures={self.failures})")


class IdempotencyGuard:
    """Guarantees tool calls execute at most once per turn_id + step + tool_name."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen: set[str] = set()

    def claim(self, key: str) -> bool:
        with self._lock:
            if key in self._seen:
                return False
            if len(self._seen) > 1000:
                self._seen.clear()
            self._seen.add(key)
            return True


# Pydantic schemas for validating shared tool arguments
class _AppNameArgs(BaseModel):
    app_name: str = Field(min_length=1)


class _ControlMediaArgs(BaseModel):
    action: str = Field(min_length=1)


class _ToggleCameraArgs(BaseModel):
    enable: bool


class _QueryArgs(BaseModel):
    query: str = Field(min_length=1)


class _UrlArgs(BaseModel):
    url: str = Field(min_length=1)


class _SwitchWindowArgs(BaseModel):
    title_query: str = Field(min_length=1)


class _RenameFileArgs(BaseModel):
    path: str = Field(min_length=1)
    new_name: str = Field(min_length=1)


class _MoveFileArgs(BaseModel):
    src_path: str = Field(min_length=1)
    dst_dir: str = Field(min_length=1)


class _WriteFileArgs(BaseModel):
    path: str = Field(min_length=1)
    content: str


class _DeleteFileArgs(BaseModel):
    path: str = Field(min_length=1)
    confirmed: bool = False


class _PathArgs(BaseModel):
    path: str = Field(min_length=1)


_PYDANTIC_SCHEMAS: dict[str, type[BaseModel]] = {
    "open_application": _AppNameArgs,
    "close_application": _AppNameArgs,
    "control_media": _ControlMediaArgs,
    "toggle_camera": _ToggleCameraArgs,
    "search_google": _QueryArgs,
    "play_youtube": _QueryArgs,
    "open_url": _UrlArgs,
    "switch_window": _SwitchWindowArgs,
    "rename_file": _RenameFileArgs,
    "move_file": _MoveFileArgs,
    "write_file": _WriteFileArgs,
    "delete_file": _DeleteFileArgs,
    "read_file": _PathArgs,
    "open_file_or_folder": _PathArgs,
}


def validate_tool_args(name: str, raw_json: str) -> tuple[bool, dict[str, Any], str]:
    try:
        parsed = json.loads(raw_json or "{}")
        if not isinstance(parsed, dict):
            return False, {}, "Tool arguments must be a JSON object."
    except json.JSONDecodeError as exc:
        return False, {}, f"Invalid JSON arguments: {exc}"

    schema = _PYDANTIC_SCHEMAS.get(name)
    if schema is None:
        return True, parsed, ""

    try:
        validated = schema(**parsed)
        return True, validated.model_dump(), ""
    except ValidationError as exc:
        return False, {}, f"Argument validation failed for {name}: {exc}"


def _extract_retry_after(exc: Exception) -> Optional[float]:
    resp = getattr(exc, "response", None)
    if resp is not None:
        headers = getattr(resp, "headers", {}) or {}
        ra = headers.get("retry-after") or headers.get("Retry-After")
        if ra:
            try:
                return float(ra)
            except ValueError:
                pass
    if "429" in str(exc):
        return 20.0
    return None


class LLMRouter:
    """Routes chat completions with persistent HTTP/2 keep-alive, 1.2s hedging, and pre-warming."""

    def __init__(self, config_path: Optional[str] = None) -> None:
        path = config_path or str(BASE_DIR / "providers.yaml")
        with open(path, "r", encoding="utf-8") as f:
            self.cfg = yaml.safe_load(f) or {}

        rcfg = self.cfg.get("router", {})
        self.connect_timeout = float(rcfg.get("connect_timeout_sec", 1.5))
        self.read_timeout = float(rcfg.get("read_timeout_sec", 10.0))
        self.hedge_delay = float(rcfg.get("hedge_delay_sec", 1.2))
        self.ping_sec = float(rcfg.get("keepalive_ping_sec", 30.0))
        fail_thresh = int(rcfg.get("failure_threshold", 2))
        cooldown = float(rcfg.get("cooldown_sec", 30.0))

        self.providers: list[dict[str, Any]] = []
        self.breakers: dict[str, CircuitBreaker] = {}
        self.clients: dict[str, OpenAI] = {}
        self._http_clients: dict[str, httpx.Client] = {}
        self.idempotency = IdempotencyGuard()

        for p in self.cfg.get("llm_providers", []):
            if not p.get("enabled", True):
                continue
            key = resolve_api_key(p["api_key_env"])
            if not key:
                continue
            name = p["name"]
            self.providers.append(p)
            self.breakers[name] = CircuitBreaker(name, fail_thresh, cooldown)
            hc = httpx.Client(
                http2=True,
                timeout=httpx.Timeout(self.read_timeout, connect=self.connect_timeout),
                limits=httpx.Limits(max_keepalive_connections=6, keepalive_expiry=60.0),
            )
            self._http_clients[name] = hc
            self.clients[name] = OpenAI(base_url=p["base_url"], api_key=key, http_client=hc)

        self._ping_running = False
        LOG.info(f"LLMRouter ready (HTTP/2 keep-alive) with providers: {[p['name'] for p in self.providers]}")

    def warm_connections(self) -> None:
        """Pre-warm DNS/TLS connections for all active providers."""
        for p in self.providers:
            name = p["name"]
            try:
                self.clients[name].models.list()
            except Exception:
                pass

    def start_keepalive_ping(self) -> None:
        if self._ping_running:
            return
        self._ping_running = True

        def _loop() -> None:
            self.warm_connections()
            while self._ping_running:
                time.sleep(self.ping_sec)
                if self._ping_running:
                    self.warm_connections()

        threading.Thread(target=_loop, name="BugguLLMKeepAlive", daemon=True).start()

    def stop(self) -> None:
        self._ping_running = False
        for hc in self._http_clients.values():
            try:
                hc.close()
            except Exception:
                pass

    def _active_providers(self) -> list[dict[str, Any]]:
        return [p for p in self.providers if self.breakers[p["name"]].allow()]

    def _open_stream(self, provider: dict[str, Any], messages: list[dict], tools: list[dict], cancel_ev: threading.Event):
        name = provider["name"]
        client = self.clients[name]
        kwargs: dict[str, Any] = {
            "model": provider["model"],
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "temperature": 0.2,
            "max_tokens": 320,
            "stream": True,
        }
        if provider.get("reasoning_effort"):
            kwargs["reasoning_effort"] = provider["reasoning_effort"]

        stream = client.chat.completions.create(**kwargs)
        it = iter(stream)
        first = next(it)
        if cancel_ev.is_set():
            try:
                stream.close()
            except Exception:
                pass
            raise RuntimeError("Hedge loser cancelled")
        return name, first, it, stream

    def stream_chat(self, messages: list[dict], tools: list[dict], turn_id: int = 0):
        """Race only the model decision (1.2s hedge); loser is cancelled immediately."""
        candidates = self._active_providers()
        if not candidates:
            raise RuntimeError("All LLM providers are circuit-open or unconfigured.")

        primary = candidates[0]
        secondary = candidates[1] if len(candidates) > 1 else None
        cancel_primary = threading.Event()
        cancel_secondary = threading.Event()

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f_primary = pool.submit(self._open_stream, primary, messages, tools, cancel_primary)
            try:
                name, first, it, stream = f_primary.result(
                    timeout=self.hedge_delay if secondary else self.read_timeout
                )
                self.breakers[name].record_success()
                log_turn(turn_id, "ROUTER", f"Primary '{name}' won")
                yield first
                for chunk in it:
                    yield chunk
                return
            except concurrent.futures.TimeoutError:
                if secondary is None:
                    raise
                log_turn(turn_id, "ROUTER", f"Hedging ({self.hedge_delay}s) '{primary['name']}' -> '{secondary['name']}'")
                f_sec = pool.submit(self._open_stream, secondary, messages, tools, cancel_secondary)
                pending = {f_primary, f_sec}
                while pending:
                    done, pending = concurrent.futures.wait(
                        pending,
                        timeout=self.read_timeout,
                        return_when=concurrent.futures.FIRST_COMPLETED,
                    )
                    if not done:
                        break
                    for fut in done:
                        try:
                            name, first, it, stream = fut.result()
                            # Cancel the loser immediately
                            if fut is f_primary:
                                cancel_secondary.set()
                            else:
                                cancel_primary.set()
                            self.breakers[name].record_success()
                            log_turn(turn_id, "ROUTER", f"Hedge winner: '{name}'")
                            yield first
                            for chunk in it:
                                yield chunk
                            return
                        except Exception as exc:
                            pname = primary["name"] if fut is f_primary else secondary["name"]
                            self.breakers[pname].record_failure(_extract_retry_after(exc))
            except Exception as exc:
                self.breakers[primary["name"]].record_failure(_extract_retry_after(exc))

        for p in candidates[1:]:
            pname = p["name"]
            try:
                name, first, it, stream = self._open_stream(p, messages, tools, threading.Event())
                self.breakers[name].record_success()
                log_turn(turn_id, "ROUTER", f"Fallback winner: '{name}'")
                yield first
                for chunk in it:
                    yield chunk
                return
            except Exception as exc:
                self.breakers[pname].record_failure(_extract_retry_after(exc))

        raise RuntimeError("All LLM providers failed for this turn.")
