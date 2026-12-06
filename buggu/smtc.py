"""Windows SMTC (GlobalSystemMediaTransportControls) media control & now-playing."""

import asyncio
import concurrent.futures
import threading
from typing import Any, Optional

from winrt.windows.media.control import (
    GlobalSystemMediaTransportControlsSessionManager as SessionManager,
    GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
)

from .events import LOG

_LOOP: Optional[asyncio.AbstractEventLoop] = None
_THREAD: Optional[threading.Thread] = None
_LOCK = threading.Lock()
_START_TIMEOUT_SEC = 3.0


def _ensure_dispatcher() -> None:
    """Lazily start the one MTA apartment thread that owns all WinRT objects."""
    global _LOOP, _THREAD
    with _LOCK:
        if _THREAD is not None and _THREAD.is_alive():
            return
        ready = threading.Event()

        def _run() -> None:
            global _LOOP
            try:
                import winrt._winrt as _wrt

                _wrt.init_apartment(_wrt.MTA)
            except Exception as exc:  # noqa: BLE001 - apartment already set is fine
                LOG.warning(f"SMTC: init_apartment note: {exc}")
            _LOOP = asyncio.new_event_loop()
            asyncio.set_event_loop(_LOOP)
            ready.set()
            _LOOP.run_forever()

        _THREAD = threading.Thread(target=_run, name="BugguWinRT", daemon=True)
        _THREAD.start()
        ready.wait(timeout=_START_TIMEOUT_SEC)


async def _get_session():
    mgr = await SessionManager.request_async()
    return mgr.get_current_session()


async def get_now_playing_async() -> dict[str, Any]:
    """Return current SMTC track info and playing status."""
    try:
        session = await _get_session()
        if session is None:
            return {"title": "", "artist": "", "app": "", "is_playing": False}
        info = session.get_playback_info()
        is_playing = info.playback_status == PlaybackStatus.PLAYING
        props = await session.try_get_media_properties_async()
        return {
            "title": (props.title or "").strip() if props else "",
            "artist": (props.artist or "").strip() if props else "",
            "app": (session.source_app_user_model_id or "").strip(),
            "is_playing": bool(is_playing),
        }
    except Exception as exc:
        LOG.warning(f"SMTC get_now_playing error: {exc}")
        return {"title": "", "artist": "", "app": "", "is_playing": False}


async def control_async(action: str) -> str:
    """Execute explicit SMTC media action (pause, play, play_pause, next, previous)."""
    act = action.lower().strip()
    try:
        session = await _get_session()
        if session is None:
            return "NO_SMTC_SESSION"
        if act in ("pause", "stop"):
            ok = await session.try_pause_async()
            return "Paused via SMTC." if ok else "SMTC pause returned False."
        if act == "play":
            ok = await session.try_play_async()
            return "Playing via SMTC." if ok else "SMTC play returned False."
        if act == "play_pause":
            ok = await session.try_toggle_play_pause_async()
            return "Toggled play/pause via SMTC." if ok else "SMTC toggle returned False."
        if act == "next":
            ok = await session.try_skip_next_async()
            return "Skipped to next via SMTC." if ok else "SMTC next returned False."
        if act == "previous":
            ok = await session.try_skip_previous_async()
            return "Skipped to previous via SMTC." if ok else "SMTC previous returned False."
        return f"Unsupported SMTC action: {action}"
    except Exception as exc:
        return f"SMTC error: {exc}"


def _run_sync(coro):
    """Run a WinRT coroutine on the single apartment-initialised dispatcher thread.

    WinRT objects are apartment-bound: calling ``SessionManager.request_async``
    from an arbitrary thread (or from inside a *different* running asyncio loop)
    raises a native ``RPC_E_WRONG_THREAD`` that abort the interpreter instead of
    raising a Python exception.  Every SMTC call therefore funnels through one
    dedicated MTA thread with its own event loop.
    """
    _ensure_dispatcher()
    loop = _LOOP
    if loop is None:  # pragma: no cover - only if the dispatcher failed to start
        coro.close()
        return None
    if threading.current_thread() is _THREAD:
        # Re-entrant call from the dispatcher itself: run it inline to avoid deadlock.
        try:
            return asyncio.run(coro)
        except Exception as exc:
            LOG.warning(f"SMTC inline call failed: {exc}")
            return None

    future = asyncio.run_coroutine_threadsafe(coro, loop)
    try:
        return future.result(timeout=6.0)
    except concurrent.futures.TimeoutError:
        future.cancel()
        LOG.warning("SMTC dispatcher timed out after 6s")
        return None
    except Exception as exc:
        LOG.warning(f"SMTC dispatcher call failed: {type(exc).__name__}: {exc}")
        return None


def get_now_playing() -> dict[str, Any]:
    return _run_sync(get_now_playing_async()) or {"title": "", "artist": "", "app": "", "is_playing": False}


def is_media_playing() -> bool:
    return bool(get_now_playing().get("is_playing", False))


def get_speaker_peak() -> float:
    """Read real-time Windows default speaker peak level (0.0 - 1.0) via CoreAudio."""
    try:
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioMeterInformation

        dev = AudioUtilities.GetSpeakers()
        iface = dev._dev.Activate(IAudioMeterInformation._iid_, CLSCTX_ALL, None)
        meter = iface.QueryInterface(IAudioMeterInformation)
        return float(meter.GetPeakValue())
    except Exception:
        return 0.0


def is_audio_actually_playing(wait_sec: float = 0.5) -> bool:
    """Verify whether audio/media is actively playing via SMTC OR real speaker peak."""
    import time

    if is_media_playing():
        return True
    steps = max(1, int(wait_sec / 0.12))
    for _ in range(steps):
        if get_speaker_peak() >= 0.005:
            return True
        time.sleep(0.12)
    return is_media_playing()


async def get_all_brave_sessions_async() -> list[dict[str, Any]]:
    """Return all SMTC sessions belonging to Brave (all PWAs/tabs share parent Brave AUMID)."""
    out: list[dict[str, Any]] = []
    try:
        mgr = await SessionManager.request_async()
        for s in mgr.get_sessions():
            aumid = (s.source_app_user_model_id or "").strip()
            if "brave" not in aumid.lower():
                continue
            info = s.get_playback_info()
            props = await s.try_get_media_properties_async()
            out.append({
                "aumid": aumid,
                "status": int(info.playback_status),
                "is_playing": info.playback_status == PlaybackStatus.PLAYING,
                "title": (props.title or "").strip() if props else "",
                "artist": (props.artist or "").strip() if props else "",
            })
    except Exception as exc:
        LOG.warning(f"SMTC get_all_brave_sessions error: {exc}")
    return out


def verify_brave_playback_title(expected_query: str, require_playing: bool = True) -> dict[str, Any]:
    """Verify playback across ALL Brave SMTC sessions by fuzzy-matching title/artist (no AUMID/peak check)."""
    from rapidfuzz import fuzz

    q = (expected_query or "").lower().strip()
    sessions = _run_sync(get_all_brave_sessions_async()) or []
    best: dict[str, Any] = {"verified": False, "score": 0, "title": "", "artist": "", "is_playing": False, "sessions": sessions}
    for s in sessions:
        if require_playing and not s["is_playing"]:
            continue
        hay = f"{s['title']} {s['artist']}".lower().strip()
        if not hay:
            continue
        score = max(fuzz.token_set_ratio(q, hay), fuzz.partial_ratio(q, hay)) if q else (100 if s["is_playing"] else 0)
        if score > best["score"]:
            best = {
                "verified": score >= 58,
                "score": score,
                "title": s["title"],
                "artist": s["artist"],
                "is_playing": s["is_playing"],
                "sessions": sessions,
            }
    return best


async def _aumid_session_op_async(aumid: str, action: str = "inspect") -> dict[str, Any]:
    """Inspect or control an SMTC session strictly by exact source_app_user_model_id."""
    status_names = {
        int(PlaybackStatus.CLOSED): "CLOSED",
        int(PlaybackStatus.OPENED): "OPENED",
        int(PlaybackStatus.CHANGING): "CHANGING",
        int(PlaybackStatus.STOPPED): "STOPPED",
        int(PlaybackStatus.PLAYING): "PLAYING",
        int(PlaybackStatus.PAUSED): "PAUSED",
    }
    target = aumid.lower().strip()
    mgr = await SessionManager.request_async()
    for s in mgr.get_sessions():
        sa = (s.source_app_user_model_id or "").strip()
        if sa.lower() != target:
            continue
        if action != "inspect":
            act = action.lower().strip()
            if act in ("pause", "stop"):
                await s.try_pause_async()
            elif act in ("play", "resume"):
                await s.try_play_async()
            elif act == "next":
                await s.try_skip_next_async()
            elif act in ("prev", "previous"):
                await s.try_skip_previous_async()
        info = s.get_playback_info()
        st_int = int(info.playback_status)
        props = await s.try_get_media_properties_async()
        return {
            "found": True,
            "aumid": sa,
            "status": status_names.get(st_int, f"UNKNOWN_{st_int}"),
            "is_playing": info.playback_status == PlaybackStatus.PLAYING,
            "title": (props.title or "").strip() if props else "",
            "artist": (props.artist or "").strip() if props else "",
        }
    return {"found": False, "aumid": aumid, "status": "NONE", "is_playing": False, "title": "", "artist": ""}


def get_aumid_session_state(aumid: str) -> dict[str, Any]:
    return _run_sync(_aumid_session_op_async(aumid, "inspect")) or {
        "found": False, "aumid": aumid, "status": "NONE", "is_playing": False, "title": "", "artist": ""
    }


def control_aumid_smtc(aumid: str, action: str) -> dict[str, Any]:
    return _run_sync(_aumid_session_op_async(aumid, action)) or {
        "found": False, "aumid": aumid, "status": "NONE", "is_playing": False, "title": "", "artist": ""
    }


def control_media_smtc(action: str) -> str:
    return _run_sync(control_async(action)) or "NO_SMTC_SESSION"
