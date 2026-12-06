"""Localhost-only WebSocket bridge for Buggu MV3 Brave extension (127.0.0.1 + token + Origin check)."""

import argparse
import asyncio
import concurrent.futures
import hmac
import json
import re
import secrets
import threading
import uuid
from http import HTTPStatus
from typing import Any, Optional

import websockets
from websockets.datastructures import Headers
from websockets.http11 import Response

from . import secrets_mgr
from .events import LOG

DEFAULT_BRIDGE_PORT = 8765
_TOKEN_KEY = "BUGGU_EXT_TOKEN"
_EXT_ID_KEY = "BUGGU_EXT_ID"

_LOOP: Optional[asyncio.AbstractEventLoop] = None
_THREAD: Optional[threading.Thread] = None
_ACTIVE_WS: Any = None
_PENDING: dict[str, concurrent.futures.Future] = {}
_LOCK = threading.Lock()
_EVENT_HANDLERS: list[Any] = []
_STUDY_ACTIVE: bool = False


def register_event_handler(cb) -> None:
    if cb not in _EVENT_HANDLERS:
        _EVENT_HANDLERS.append(cb)


def set_study_active(active: bool) -> None:
    global _STUDY_ACTIVE
    _STUDY_ACTIVE = bool(active)
    if not is_connected() or _LOOP is None:
        return
    payload = json.dumps({"type": "study_state", "study_active": _STUDY_ACTIVE})

    async def _send():
        with _LOCK:
            ws = _ACTIVE_WS
        if ws is not None:
            await ws.send(payload)

    try:
        asyncio.run_coroutine_threadsafe(_send(), _LOOP)
    except Exception:
        pass


def get_or_create_token() -> str:
    """Return existing bridge token from Windows Credential Manager, or generate one on first install."""
    tok = secrets_mgr.get_secret(_TOKEN_KEY)
    if not tok:
        tok = secrets.token_urlsafe(32)
        secrets_mgr.set_secret(_TOKEN_KEY, tok)
        LOG.info("Generated new Buggu extension bridge token in Windows Credential Manager.")
    return tok


def set_extension_id(ext_id: str) -> None:
    clean = re.sub(r"[^a-z]", "", (ext_id or "").lower().strip())
    if clean:
        secrets_mgr.set_secret(_EXT_ID_KEY, clean)
        LOG.info(f"Pinned Buggu extension ID in Credential Manager: {clean}")


def _sanitize_untrusted(val: Any) -> Any:
    """Strip control chars from page-derived strings; always treat as untrusted data."""
    if isinstance(val, str):
        return re.sub(r"[\x00-\x1f\x7f]+", " ", val).strip()[:500]
    if isinstance(val, dict):
        return {str(k): _sanitize_untrusted(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_sanitize_untrusted(v) for v in val[:25]]
    return val


def _process_request(connection, request):
    """Reject any non-chrome-extension Origin or mismatched extension ID before WebSocket upgrade."""
    origin = (request.headers.get("Origin") or "").strip()
    expected_id = secrets_mgr.get_secret(_EXT_ID_KEY)
    if not origin.startswith("chrome-extension://"):
        LOG.warning(f"EXT_BRIDGE REJECTED Origin={origin!r} (not chrome-extension://)")
        return Response(HTTPStatus.FORBIDDEN, "Forbidden Origin", Headers([("Content-Type", "text/plain")]), b"Forbidden Origin")
    if expected_id and origin.lower() != f"chrome-extension://{expected_id.lower()}":
        LOG.warning(f"EXT_BRIDGE REJECTED Origin={origin!r} (expected chrome-extension://{expected_id})")
        return Response(HTTPStatus.FORBIDDEN, "Extension ID mismatch", Headers([("Content-Type", "text/plain")]), b"Forbidden Extension ID")
    return None


async def _ws_handler(websocket) -> None:
    global _ACTIVE_WS
    expected_token = get_or_create_token()
    try:
        raw_auth = await asyncio.wait_for(websocket.recv(), timeout=5.0)
        auth_msg = json.loads(raw_auth)
    except Exception as exc:
        LOG.warning(f"EXT_BRIDGE AUTH FAILED (invalid/timeout first message): {exc}")
        await websocket.close(code=4001, reason="Auth required")
        return

    if (
        not isinstance(auth_msg, dict)
        or auth_msg.get("type") != "auth"
        or not hmac.compare_digest(str(auth_msg.get("token", "")), expected_token)
    ):
        LOG.warning("EXT_BRIDGE REJECTED: invalid auth token in first WebSocket message.")
        await websocket.close(code=4001, reason="Invalid token")
        return

    await websocket.send(json.dumps({"type": "auth_ok"}))
    await websocket.send(json.dumps({"type": "study_state", "study_active": _STUDY_ACTIVE}))
    with _LOCK:
        _ACTIVE_WS = websocket
    LOG.info("EXT_BRIDGE: Brave MV3 extension authenticated and connected.")

    try:
        async for raw in websocket:
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            if not isinstance(msg, dict):
                continue
            if msg.get("type") == "ping":
                await websocket.send(json.dumps({"type": "pong"}))
                continue
            if msg.get("type") == "tab_event":
                clean_ev = _sanitize_untrusted(msg)
                for cb in list(_EVENT_HANDLERS):
                    try:
                        cb(clean_ev)
                    except Exception:
                        pass
                continue
            req_id = msg.get("id")
            if req_id and req_id in _PENDING:
                fut = _PENDING.pop(req_id, None)
                if fut and not fut.done():
                    fut.set_result(_sanitize_untrusted(msg))
    except websockets.ConnectionClosed:
        pass
    finally:
        with _LOCK:
            if _ACTIVE_WS is websocket:
                _ACTIVE_WS = None
        LOG.info("EXT_BRIDGE: Brave MV3 extension disconnected.")


def _run_server(port: int, ready: threading.Event) -> None:
    global _LOOP

    async def _serve():
        async with websockets.serve(
            _ws_handler,
            "127.0.0.1",
            port,
            process_request=_process_request,
        ):
            ready.set()
            await asyncio.Future()

    _LOOP = asyncio.new_event_loop()
    asyncio.set_event_loop(_LOOP)
    try:
        _LOOP.run_until_complete(_serve())
    except Exception as exc:
        LOG.warning(f"EXT_BRIDGE server stopped: {exc}")
        ready.set()


def start_bridge(port: int = DEFAULT_BRIDGE_PORT) -> None:
    global _THREAD
    if _THREAD and _THREAD.is_alive():
        return
    get_or_create_token()
    ready = threading.Event()
    _THREAD = threading.Thread(target=_run_server, args=(port, ready), name="BugguExtBridge", daemon=True)
    _THREAD.start()
    ready.wait(timeout=2.0)


def stop_bridge() -> None:
    if _LOOP and _LOOP.is_running():
        _LOOP.call_soon_threadsafe(_LOOP.stop)


def is_connected() -> bool:
    with _LOCK:
        return _ACTIVE_WS is not None


def send_command(cmd: str, params: Optional[dict[str, Any]] = None, timeout: float = 4.0) -> dict[str, Any]:
    """Send a structured command to the connected MV3 extension (no arbitrary JS)."""
    if not is_connected() or _LOOP is None:
        return {"ok": False, "error": "EXTENSION_NOT_CONNECTED"}

    req_id = uuid.uuid4().hex[:12]
    fut: concurrent.futures.Future = concurrent.futures.Future()
    _PENDING[req_id] = fut
    payload = json.dumps({"id": req_id, "cmd": cmd, "params": params or {}})

    async def _send():
        with _LOCK:
            ws = _ACTIVE_WS
        if ws is None:
            raise RuntimeError("EXTENSION_NOT_CONNECTED")
        await ws.send(payload)

    asyncio.run_coroutine_threadsafe(_send(), _LOOP)
    try:
        return fut.result(timeout=timeout)
    except Exception as exc:
        _PENDING.pop(req_id, None)
        return {"ok": False, "error": str(exc)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Buggu MV3 Extension Bridge helper")
    ap.add_argument("--print-token", action="store_true", help="Print bridge token for extension options page")
    ap.add_argument("--set-ext-id", default="", help="Pin Brave extension ID for strict Origin check")
    args = ap.parse_args()
    if args.set_ext_id:
        set_extension_id(args.set_ext_id)
    if args.print_token or not args.set_ext_id:
        print("Bridge Token:", get_or_create_token())
        print("Bridge Port :", DEFAULT_BRIDGE_PORT)
        print("Pinned ExtID:", secrets_mgr.get_secret(_EXT_ID_KEY) or "(not pinned yet)")
