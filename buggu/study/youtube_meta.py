"""YouTube metadata fetcher using yt-dlp (metadata only: title, channel, duration, categories), cached by videoId."""

from __future__ import annotations

import threading
from typing import Any, Callable, Optional

_CACHE_LOCK = threading.Lock()
_META_CACHE: dict[str, dict[str, Any]] = {}


def get_cached_metadata(video_id: str) -> Optional[dict[str, Any]]:
    with _CACHE_LOCK:
        return _META_CACHE.get(video_id)


def put_cached_metadata(video_id: str, meta: dict[str, Any]) -> None:
    if not video_id:
        return
    with _CACHE_LOCK:
        _META_CACHE[video_id] = dict(meta)


def clear_metadata_cache() -> None:
    with _CACHE_LOCK:
        _META_CACHE.clear()


def fetch_youtube_metadata(video_id: str, timeout_s: float = 6.0) -> Optional[dict[str, Any]]:
    """Fetch YouTube video metadata via yt-dlp without downloading media."""
    vid = (video_id or "").strip()
    if not vid:
        return None
    cached = get_cached_metadata(vid)
    if cached is not None:
        return cached

    try:
        import yt_dlp

        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "extract_flat": False,
            "socket_timeout": timeout_s,
            "noplaylist": True,
        }
        url = f"https://www.youtube.com/watch?v={vid}"
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
        if not isinstance(info, dict):
            return None
        meta = {
            "video_id": vid,
            "title": str(info.get("title") or "").strip(),
            "channel": str(info.get("channel") or info.get("uploader") or "").strip(),
            "duration": int(info.get("duration") or 0),
            "categories": list(info.get("categories") or []),
        }
        put_cached_metadata(vid, meta)
        return meta
    except Exception:
        return None


def fetch_youtube_metadata_async(
    video_id: str,
    on_ready: Callable[[str, Optional[dict[str, Any]]], None],
) -> None:
    """Resolve YouTube metadata in a background thread and invoke on_ready(video_id, meta)."""
    vid = (video_id or "").strip()
    if not vid:
        return
    cached = get_cached_metadata(vid)
    if cached is not None:
        on_ready(vid, cached)
        return

    def _worker():
        meta = fetch_youtube_metadata(vid)
        on_ready(vid, meta)

    threading.Thread(target=_worker, name=f"BugguYTMeta_{vid[:8]}", daemon=True).start()
