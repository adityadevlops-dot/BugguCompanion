"""Event-driven SMTC listener using WinRT SessionManager events (no polling)."""

from __future__ import annotations

import asyncio
import threading
from typing import Any, Callable, Optional

from winrt.windows.media.control import (
    GlobalSystemMediaTransportControlsSessionManager as SessionManager,
    GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
)

from ..events import LOG


class SMTCEventMonitor:
    """Subscribes to WinRT SMTC sessions_changed, media_properties_changed, and playback_info_changed."""

    def __init__(self, on_media_changed: Callable[[dict[str, Any]], None]) -> None:
        self.on_media_changed = on_media_changed
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._mgr: Any = None
        self._session_tokens: list[tuple[Any, Any, Any]] = []
        self._mgr_token: Any = None

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run_loop, name="BugguSMTCEvents", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)

    def _run_loop(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._subscribe())
            self._loop.run_forever()
        except Exception as exc:
            LOG.warning(f"SMTCEventMonitor error: {exc}")
        finally:
            self._cleanup()
            self._loop.close()

    async def _subscribe(self) -> None:
        self._mgr = await SessionManager.request_async()
        self._mgr_token = self._mgr.add_sessions_changed(
            lambda _sender, _args: self._schedule_refresh()
        )
        self._attach_sessions()
        await self._emit_current()

    def _schedule_refresh(self) -> None:
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(lambda: asyncio.create_task(self._on_sessions_changed()))

    async def _on_sessions_changed(self) -> None:
        self._detach_sessions()
        self._attach_sessions()
        await self._emit_current()

    def _attach_sessions(self) -> None:
        if not self._mgr:
            return
        try:
            for s in self._mgr.get_sessions():
                t_prop = s.add_media_properties_changed(
                    lambda _s, _a: self._schedule_emit()
                )
                t_play = s.add_playback_info_changed(
                    lambda _s, _a: self._schedule_emit()
                )
                self._session_tokens.append((s, t_prop, t_play))
        except Exception:
            pass

    def _detach_sessions(self) -> None:
        for s, t_prop, t_play in self._session_tokens:
            try:
                s.remove_media_properties_changed(t_prop)
            except Exception:
                pass
            try:
                s.remove_playback_info_changed(t_play)
            except Exception:
                pass
        self._session_tokens.clear()

    def _schedule_emit(self) -> None:
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(lambda: asyncio.create_task(self._emit_current()))

    async def _emit_current(self) -> None:
        if not self._mgr:
            return
        try:
            session = self._mgr.get_current_session()
            if session is None:
                self.on_media_changed({"app": "", "is_playing": False, "title": "", "artist": ""})
                return
            info = session.get_playback_info()
            is_playing = info.playback_status == PlaybackStatus.PLAYING
            props = await session.try_get_media_properties_async()
            self.on_media_changed({
                "app": (session.source_app_user_model_id or "").strip(),
                "is_playing": bool(is_playing),
                "title": (props.title or "").strip() if props else "",
                "artist": (props.artist or "").strip() if props else "",
            })
        except Exception:
            pass

    def _cleanup(self) -> None:
        self._detach_sessions()
        if self._mgr and self._mgr_token is not None:
            try:
                self._mgr.remove_sessions_changed(self._mgr_token)
            except Exception:
                pass
            self._mgr_token = None
