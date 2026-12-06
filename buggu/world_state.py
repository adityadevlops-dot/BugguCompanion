"""Scoped WorldState tracker: sends only intent-relevant context and filters sensitive titles."""

import collections
import threading
import time
from typing import Any, Optional

from . import app_registry, browser_ctrl, smtc
from .config import SENSITIVE_SCREEN_KEYWORDS
from .secrets_mgr import redact_pii

_LOCK = threading.Lock()
_LAST_REFERENT: Optional[dict[str, Any]] = None
_LAST_RESULTS: collections.deque[str] = collections.deque(maxlen=3)
_REFERENT_TTL_SEC = 60.0


def _is_sensitive_title(title: str) -> bool:
    low = (title or "").lower()
    return any(kw in low for kw in SENSITIVE_SCREEN_KEYWORDS)


def set_referent(ref_type: str, ref_id: str, label: str) -> None:
    global _LAST_REFERENT
    with _LOCK:
        _LAST_REFERENT = {
            "type": ref_type,
            "id": ref_id,
            "label": redact_pii(label),
            "ts": time.monotonic(),
        }


def record_tool_result(tool_name: str, summary: str) -> None:
    with _LOCK:
        _LAST_RESULTS.append(f"{tool_name}: {redact_pii(summary[:120])}")


def get_referent() -> Optional[dict[str, Any]]:
    with _LOCK:
        if _LAST_REFERENT is None:
            return None
        if (time.monotonic() - _LAST_REFERENT["ts"]) > _REFERENT_TTL_SEC:
            return None
        return dict(_LAST_REFERENT)


def snapshot_text(intent_text: str = "") -> str:
    """Build scoped WorldState containing only what the current intent needs, excluding sensitive titles."""
    low = intent_text.lower()
    lines: list[str] = []

    need_window = any(k in low for k in ("close", "switch", "window", "app", "open", "it", "this", "screen")) or not low
    need_media = any(k in low for k in ("song", "music", "video", "play", "pause", "stop", "next", "this", "it")) or not low
    need_tabs = any(k in low for k in ("tab", "brave", "youtube", "browser", "close", "switch")) or not low

    if need_window:
        fg = app_registry.get_foreground_window_title() or "Unknown"
        lines.append(f"Foreground Window: {'[REDACTED_SENSITIVE]' if _is_sensitive_title(fg) else redact_pii(fg)}")

    if need_media:
        np_info = smtc.get_now_playing()
        media_str = (
            f"{np_info['title']} - {np_info['artist']} (playing={np_info['is_playing']})"
            if np_info.get("title")
            else f"playing={np_info.get('is_playing', False)}"
        )
        lines.append(f"Now Playing (SMTC): {redact_pii(media_str)}")

    if need_tabs:
        tabs = [t for t in browser_ctrl.list_tabs() if not _is_sensitive_title(t.get("title", "")) and not _is_sensitive_title(t.get("url", ""))]
        tabs_str = "; ".join(redact_pii(t["title"][:40]) for t in tabs[:5]) if tabs else "None"
        lines.append(f"Brave Tabs: {tabs_str}")

    ref = get_referent()
    if ref:
        lines.append(f"Last Referent (<60s): {ref['type']}:{ref['label']} ({ref['id']})")

    with _LOCK:
        if _LAST_RESULTS:
            lines.append("Last Tool Results: " + " | ".join(_LAST_RESULTS))

    return "\n".join(lines)
