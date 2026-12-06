"""3-way Study Mode classifier: STUDY / NEUTRAL / DISTRACTION (+ PENDING for unresolved YouTube)."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Callable, Optional

from .youtube_meta import get_cached_metadata

LABEL_STUDY = "STUDY"
LABEL_NEUTRAL = "NEUTRAL"
LABEL_DISTRACTION = "DISTRACTION"
LABEL_PENDING = "PENDING"

DISTRACTION_PROCESSES = frozenset({
    "steam.exe",
    "steamwebhelper.exe",
    "valorant.exe",
    "valorant-win64-shipping.exe",
    "riotclientservices.exe",
    "epicgameslauncher.exe",
    "netflix.exe",
    "disneyplus.exe",
    "primevideo.exe",
})

DISTRACTION_DOMAINS = (
    "instagram.com",
    "netflix.com",
    "hotstar.com",
    "primevideo.com",
    "netmirror",
    "twitch.tv",
    "9gag.com",
    "reddit.com",
    "facebook.com",
    "x.com",
    "twitter.com",
)

STUDY_PROCESSES = frozenset({
    "code.exe",
    "pycharm64.exe",
    "idea64.exe",
    "obsidian.exe",
    "anki.exe",
    "notion.exe",
    "acrord32.exe",
    "winword.exe",
    "onenote.exe",
    "windowsterminal.exe",
    "powershell.exe",
    "cmd.exe",
})

STUDY_DOMAINS = (
    "colab.research.google.com",
    "notion.so",
    "github.com",
    "stackoverflow.com",
    "leetcode.com",
    "geeksforgeeks.org",
    "docs.python.org",
    "arxiv.org",
    "coursera.org",
    "nptel.ac.in",
    "meet.google.com",
)

_YT_DISTRACTION_KEYWORDS = (
    "trailer",
    "teaser",
    "official video",
    "roast",
    "prank",
    "comedy",
    "standup",
    "stand-up",
    "vlog",
    "gameplay",
    "highlights",
    "unboxing",
    "movie",
    "web series",
    "shorts",
)

_YT_MUSIC_KEYWORDS = (
    "song",
    "music",
    "lofi",
    "lo-fi",
    "lyrics",
    "audio",
    "album",
    "bgm",
    "playlist",
)

_YT_STUDY_KEYWORDS = (
    "lecture",
    "tutorial",
    "course",
    "class",
    "explained",
    "algorithm",
    "data structures",
    "dsa",
    "programming",
    "coding",
    "python",
    "math",
    "physics",
    "chemistry",
    "gate",
    "ncert",
    "iit",
    "mit",
    "stanford",
    "full course",
)

_LLM_YT_CACHE: dict[tuple[str, str], str] = {}


@dataclass(frozen=True)
class Classification:
    label: str  # STUDY | NEUTRAL | DISTRACTION | PENDING
    reason: str
    confidence: float
    meta: dict[str, Any] = field(default_factory=dict)


def _match_rules(
    rules: list[dict[str, Any]],
    process: str,
    domain: str,
    channel: str,
    video_id: str,
    aumid: str,
) -> Optional[Classification]:
    """Check session rules first, then global rules."""
    ordered = [r for r in rules if r.get("scope") == "session"] + [
        r for r in rules if r.get("scope") == "global"
    ]
    candidates = {
        "video_id": video_id.lower(),
        "channel": channel.lower(),
        "domain": domain.lower(),
        "aumid": aumid.lower(),
        "process": process.lower(),
    }
    for r in ordered:
        kind = str(r.get("kind", "")).lower()
        val = str(r.get("value", "")).lower()
        action = str(r.get("action", "")).lower()
        cur = candidates.get(kind, "")
        if not val or not cur:
            continue
        if cur == val or (kind in ("domain", "channel") and val in cur):
            if action == "allow":
                return Classification(LABEL_STUDY, f"rule:{kind}:{val}", 0.98, {kind: cur})
            if action == "block":
                return Classification(LABEL_DISTRACTION, f"rule_block:{kind}:{val}", 0.98, {kind: cur})
    return None


def _llm_classify_youtube(meta: dict[str, Any], goal: str) -> str:
    """Call LLM with ONLY YouTube metadata and session goal (never screen contents)."""
    vid = str(meta.get("video_id") or "")
    key = (vid, goal.lower().strip())
    if key in _LLM_YT_CACHE:
        return _LLM_YT_CACHE[key]
    try:
        from ..llm import _ROUTER

        prompt = (
            "Classify this YouTube video for a student's study session as exactly one word: "
            "STUDY, NEUTRAL, or DISTRACTION.\n"
            f"Study Goal: {goal or 'general study'}\n"
            f"Video Title: {meta.get('title', '')}\n"
            f"Channel: {meta.get('channel', '')}\n"
            f"Duration Seconds: {meta.get('duration', 0)}\n"
            f"Categories: {', '.join(meta.get('categories') or [])}\n"
            "Reply with ONLY one word: STUDY, NEUTRAL, or DISTRACTION."
        )
        res = _ROUTER.chat([{"role": "user", "content": prompt}], tools=None, temperature=0.0, max_tokens=8)
        ans = (res.get("content") or "").strip().upper()
        for lbl in (LABEL_STUDY, LABEL_DISTRACTION, LABEL_NEUTRAL):
            if lbl in ans:
                _LLM_YT_CACHE[key] = lbl
                return lbl
    except Exception:
        pass
    _LLM_YT_CACHE[key] = LABEL_NEUTRAL
    return LABEL_NEUTRAL


class StudyClassifier:
    """Stateless 3-way classifier over foreground, tab, media, and fullscreen signals."""

    def __init__(
        self,
        yt_llm_fn: Optional[Callable[[dict[str, Any], str], str]] = None,
    ) -> None:
        self.yt_llm_fn = yt_llm_fn or _llm_classify_youtube

    def classify(
        self,
        *,
        process: str = "",
        aumid: str = "",
        domain: str = "",
        video_id: str = "",
        is_shorts: bool = False,
        channel: str = "",
        yt_meta: Optional[dict[str, Any]] = None,
        fullscreen_d3d: bool = False,
        music_allowed: bool = False,
        is_typing: bool = False,
        media_title: str = "",
        media_playing: bool = False,
        goal: str = "",
        rules: Optional[list[dict[str, Any]]] = None,
        allow_llm: bool = True,
    ) -> Classification:
        proc = (process or "").lower().strip()
        dom = (domain or "").lower().strip().lstrip("www.")
        vid = (video_id or "").strip()
        aum = (aumid or "").strip()

        # Resolve cached YouTube metadata if available
        meta = yt_meta or (get_cached_metadata(vid) if vid else None)
        ch = (channel or (meta.get("channel") if meta else "") or "").strip()

        # (a) study_rules (session first, then global)
        rule_hit = _match_rules(rules or [], proc, dom, ch, vid, aum)
        if rule_hit is not None:
            return rule_hit

        # (b1) /shorts/ URLs are always DISTRACTION
        if is_shorts:
            return Classification(
                LABEL_DISTRACTION,
                "youtube_shorts",
                0.98,
                {"domain": dom or "youtube.com", "video_id": vid},
            )

        # (b2) Built-in distraction processes
        if proc in DISTRACTION_PROCESSES:
            return Classification(LABEL_DISTRACTION, f"process:{proc}", 0.96, {"process": proc})

        # (b3) Fullscreen D3D (games / fullscreen video) unless in study/Meet/allowed
        if fullscreen_d3d and proc not in STUDY_PROCESSES and "meet.google.com" not in dom:
            return Classification(
                LABEL_DISTRACTION,
                "fullscreen_d3d",
                0.95,
                {"process": proc or "fullscreen_d3d"},
            )

        # (b4) Built-in distraction domains
        for d in DISTRACTION_DOMAINS:
            if d in dom:
                return Classification(LABEL_DISTRACTION, f"domain:{d}", 0.95, {"domain": dom})

        # YouTube without a specific resolved video_id (e.g. homepage/feed or no extension)
        if "youtube.com" in dom and not vid:
            return Classification(LABEL_DISTRACTION, "youtube_unverified_feed", 0.88, {"domain": dom})

        # (b5) Built-in study processes & domains
        if proc in STUDY_PROCESSES:
            return Classification(LABEL_STUDY, f"study_process:{proc}", 0.90, {"process": proc})
        for d in STUDY_DOMAINS:
            if d in dom:
                return Classification(LABEL_STUDY, f"study_domain:{d}", 0.90, {"domain": dom})

        # (c) YouTube video classification via yt-dlp metadata
        if vid:
            if meta is None:
                return Classification(LABEL_PENDING, "youtube_meta_pending", 0.0, {"video_id": vid, "domain": dom or "youtube.com"})
            title_low = str(meta.get("title") or "").lower()
            cats = [str(c).lower() for c in (meta.get("categories") or [])]
            duration = int(meta.get("duration") or 0)
            out_meta = {"domain": dom or "youtube.com", "video_id": vid, "channel": ch}

            if any(k in title_low for k in _YT_MUSIC_KEYWORDS) and music_allowed:
                return Classification(LABEL_NEUTRAL, "youtube_music_allowed", 0.85, out_meta)

            if any(k in title_low for k in _YT_DISTRACTION_KEYWORDS):
                return Classification(LABEL_DISTRACTION, "youtube_entertainment_title", 0.92, out_meta)

            goal_tokens = [t for t in re.split(r"\W+", (goal or "").lower()) if len(t) >= 3]
            goal_match = any(t in title_low for t in goal_tokens)
            edu_cat = any(c in ("education", "science & technology", "howto & style") for c in cats)
            study_kw = any(k in title_low for k in _YT_STUDY_KEYWORDS)

            if (edu_cat and (goal_match or study_kw or duration >= 600)) or (goal_match and study_kw):
                return Classification(LABEL_STUDY, "youtube_edu_match", 0.90, out_meta)

            if allow_llm:
                lbl = self.yt_llm_fn(meta, goal)
                return Classification(lbl, "youtube_llm", 0.75, out_meta)
            return Classification(LABEL_NEUTRAL, "youtube_unresolved", 0.50, out_meta)

        # (d) Background music playback when music_allowed is True (and not on a distraction foreground)
        if media_playing and music_allowed and (is_typing or proc in STUDY_PROCESSES or not dom):
            return Classification(LABEL_NEUTRAL, "music_allowed", 0.85, {"process": proc})

        # Everything unknown is NEUTRAL (never alerts)
        return Classification(LABEL_NEUTRAL, "unknown_neutral", 0.50, {"process": proc, "domain": dom})
