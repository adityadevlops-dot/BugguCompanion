"""Brave Browser controller via Chrome DevTools Protocol (CDP) + YouTube JS control."""

import os
import re
import subprocess
import threading
import time
import urllib.parse
from typing import Any, Optional

import requests

from .config import BRAVE_CDP_PORT, BRAVE_CDP_PROFILE_DIR, BRAVE_PATH, YOUTUBE_API_KEY

_CDP_BASE = f"http://127.0.0.1:{BRAVE_CDP_PORT}"


def _cdp_alive() -> bool:
    try:
        r = requests.get(f"{_CDP_BASE}/json/version", timeout=0.6)
        return r.status_code == 200
    except Exception:
        return False


def ensure_brave_cdp() -> bool:
    """Launch a separate Buggu Brave instance bound to 127.0.0.1:9222 without killing user's Brave."""
    if _cdp_alive():
        return True
    if not BRAVE_PATH:
        return False
    subprocess.Popen(
        [
            BRAVE_PATH,
            f"--remote-debugging-port={BRAVE_CDP_PORT}",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={BRAVE_CDP_PROFILE_DIR}",
            "--no-first-run",
        ]
    )
    deadline = time.monotonic() + 6.0
    while time.monotonic() < deadline:
        if _cdp_alive():
            return True
        time.sleep(0.2)
    return False


def _connect_cdp_with_backoff():
    """Connect Playwright over CDP with exponential backoff."""
    from playwright.sync_api import sync_playwright

    delay = 0.2
    for attempt in range(3):
        try:
            pw = sync_playwright().start()
            browser = pw.chromium.connect_over_cdp(_CDP_BASE)
            return pw, browser
        except Exception:
            if attempt == 2:
                raise
            time.sleep(delay)
            delay *= 2
    raise RuntimeError("CDP reconnect failed")


def list_tabs() -> list[dict[str, Any]]:
    """List open page tabs in Brave CDP."""
    if not _cdp_alive():
        return []
    try:
        r = requests.get(f"{_CDP_BASE}/json/list", timeout=1.0)
        return [
            {"id": t["id"], "title": t.get("title", ""), "url": t.get("url", "")}
            for t in r.json()
            if t.get("type") == "page"
        ]
    except Exception:
        return []


def activate_tab(query: str) -> str:
    """Activate a Brave tab by ID or partial title/URL."""
    tabs = list_tabs()
    q = query.lower().strip()
    for t in tabs:
        if t["id"] == query or q in t["title"].lower() or q in t["url"].lower():
            requests.get(f"{_CDP_BASE}/json/activate/{t['id']}", timeout=1.0)
            return f"Activated tab: {t['title']}"
    return f"No Brave tab matching '{query}'."


def close_tab(query: str) -> str:
    """Close a Brave tab by ID or partial title/URL, and verify it actually closed."""
    tabs = list_tabs()
    q = query.lower().strip()
    for t in tabs:
        if t["id"] == query or q in t["title"].lower() or q in t["url"].lower():
            requests.get(f"{_CDP_BASE}/json/close/{t['id']}", timeout=1.0)
            time.sleep(0.3)
            remaining_ids = {rt["id"] for rt in list_tabs()}
            if t["id"] not in remaining_ids:
                return f"Verified closed tab: {t['title']}"
            return f"Tab close bheja tha par '{t['title']}' abhi bhi open dikh raha hai."

    # Fallback: user's normal Brave / PWA window (non-CDP)
    from . import app_registry

    matches = app_registry._find_windows(query)
    if matches:
        hwnd, title = matches[0]
        if "brave" in title.lower():
            import pyautogui

            app_registry.switch_to_window(title)
            time.sleep(0.15)
            pyautogui.hotkey("ctrl", "w")
            time.sleep(0.35)
            new_fg = app_registry.get_foreground_window_title()
            if new_fg != title:
                return f"Verified closed Brave tab: {title}"
            return f"Ctrl+W bheja par '{title}' abhi bhi active dikh raha hai."
        return app_registry.close_window_gracefully(query)
    return f"No open tab or window matching '{query}'."


def read_active_tab_text(max_chars: int = 3500) -> str:
    """Read title, URL, and visible innerText of the active Brave CDP tab without a screenshot."""
    if not _cdp_alive():
        return ""
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(_CDP_BASE)
            for ctx in browser.contexts:
                for page in ctx.pages:
                    try:
                        vis = page.evaluate("document.visibilityState")
                        if vis == "visible":
                            title = page.title()
                            url = page.url
                            text = page.evaluate("document.body ? document.body.innerText : ''")
                            snippet = " ".join((text or "").split())[:max_chars]
                            return f"Title: {title}\nURL: {url}\nContent: {snippet}"
                    except Exception:
                        continue
    except Exception:
        pass
    return ""


def youtube_video_js(action: str, value: float = 0.0) -> str:
    """Control YouTube: MV3 extension bridge first (with autoplay rect click), then PWA SMTC, then CDP/keys."""
    from . import ext_bridge, pwa_identity, smtc
    import pyautogui
    pyautogui.FAILSAFE = False

    act = action.lower().strip()
    yt_info = pwa_identity.discover_pwas().get("youtube")
    yt_aumid = yt_info["aumid"] if yt_info else ""

    if ext_bridge.is_connected():
        cmd_map = {"pause": ("pause", {}), "play": ("play", {}), "resume": ("play", {}), "skip_ad": ("skip_ad", {})}
        if act in cmd_map:
            c, p = cmd_map[act]
            res = ext_bridge.send_command(c, {"site": "youtube", **p})
            if res.get("ok"):
                return f"YouTube extension ({act}): {res.get('result')}"
            r_obj = res.get("result") or {}
            if act in ("play", "resume") and r_obj.get("autoplay_blocked") and r_obj.get("rect"):
                if yt_aumid and pwa_identity.is_foreground_aumid(yt_aumid):
                    rc = r_obj["rect"]
                    pyautogui.click(rc["x"], rc["y"])
                    return "Autoplay blocked; clicked <video> exact screen rect."
        elif act == "seek":
            res = ext_bridge.send_command("seek", {"site": "youtube", "seconds": float(value)})
            if res.get("ok"):
                return f"YouTube seeked via extension: {res.get('result')}"
        elif act == "speed":
            spd = max(0.25, min(4.0, float(value) or 1.0))
            res = ext_bridge.send_command("set_speed", {"site": "youtube", "speed": spd})
            if res.get("ok"):
                return f"YouTube speed set to {spd}x via extension."

    if act in ("pause", "play", "resume", "next", "prev", "previous"):
        if yt_info:
            st = smtc.get_aumid_session_state(yt_aumid)
            if st.get("found"):
                res = smtc.control_aumid_smtc(yt_aumid, act)
                return f"YouTube PWA SMTC ({act}): status={res['status']}, title={res['title']}"

    if not ensure_brave_cdp():
        return _youtube_keyboard_fallback(action, value)
    pw = None
    try:
        pw, browser = _connect_cdp_with_backoff()
        for ctx in browser.contexts:
            for page in ctx.pages:
                if "youtube.com/watch" in page.url:
                    # Detect and skip YouTube ads before controlling playback
                    ad_active = page.evaluate(
                        "Boolean(document.querySelector('.html5-video-player.ad-showing'))"
                    )
                    if ad_active:
                        skipped = page.evaluate(
                            """() => {
                                const btn = document.querySelector('.ytp-skip-ad-button, .ytp-ad-skip-button, .ytp-ad-skip-button-modern');
                                if (btn) { btn.click(); return true; }
                                return false;
                            }"""
                        )
                        if skipped:
                            time.sleep(0.3)
                        else:
                            return "An unskippable YouTube ad is playing right now."

                    act = action.lower().strip()
                    if act == "pause":
                        page.evaluate("document.querySelector('video')?.pause()")
                        return "YouTube video paused via CDP."
                    if act == "play":
                        page.evaluate("document.querySelector('video')?.play()")
                        return "YouTube video playing via CDP."
                    if act == "seek":
                        page.evaluate(f"(() => {{ const v = document.querySelector('video'); if (v) v.currentTime += {float(value)}; }})()")
                        return f"Seeked YouTube video by {value}s."
                    if act == "speed":
                        spd = max(0.25, min(4.0, float(value) or 1.0))
                        actual = page.evaluate(
                            f"(() => {{ const v = document.querySelector('video'); if (!v) return null; v.playbackRate = {spd}; return v.playbackRate; }})()"
                        )
                        if actual is not None:
                            return f"YouTube speed set to {actual}x."
                        return "Video element nahi mila speed change karne ke liye."
        # Fallback: non-CDP YouTube / Brave PWA window
        return _youtube_keyboard_fallback(action, value)
    except Exception as exc:
        return f"CDP video control error: {exc}"
    finally:
        if pw is not None:
            try:
                pw.stop()
            except Exception:
                pass


def _youtube_keyboard_fallback(action: str, value: float = 0.0) -> str:
    """Fallback YouTube control via focused window shortcuts when CDP tab isn't open."""
    from . import app_registry
    import pyautogui

    wins = app_registry._find_windows("youtube")
    if not wins:
        return "No active YouTube window or tab found."
    app_registry.switch_to_window(wins[0][1])
    time.sleep(0.15)
    act = action.lower().strip()
    if act in ("pause", "play", "resume"):
        pyautogui.press("k")
        return f"Sent YouTube {act} (k) to {wins[0][1]}."
    if act == "next":
        pyautogui.hotkey("shift", "n")
        return f"Sent YouTube next (Shift+N) to {wins[0][1]}."
    if act in ("prev", "previous"):
        pyautogui.hotkey("shift", "p")
        return f"Sent YouTube previous (Shift+P) to {wins[0][1]}."
    if act == "seek":
        pyautogui.press("l" if value >= 0 else "j")
        return f"Seeked YouTube in {wins[0][1]}."
    if act == "speed":
        spd = float(value) or 1.0
        steps = 4 if spd >= 2.0 else (2 if spd >= 1.5 else (1 if spd > 1.0 else 0))
        if spd > 1.0:
            for _ in range(steps):
                pyautogui.hotkey("shift", ".")
            return f"Increased YouTube playback speed (~{spd}x) in {wins[0][1]}."
        elif spd < 1.0:
            pyautogui.hotkey("shift", ",")
            return f"Decreased YouTube playback speed in {wins[0][1]}."
        return "Use Shift+, or Shift+. to reset to 1x."
    return "No active YouTube watch tab found in Brave."


def pick_youtube_recommendation(selection: str = "1") -> str:
    """Pick and play a visible YouTube video/recommendation by position ('niche wala', '2nd') or title."""
    sel = selection.lower().strip()
    idx_map = {
        "1": 0, "first": 0, "1st": 0, "top": 0, "pehla": 0,
        "2": 1, "second": 1, "2nd": 1, "niche": 1, "niche wala": 1, "neeche": 1, "neeche wala": 1, "next": 1, "agla": 1, "dusra": 1,
        "3": 2, "third": 2, "3rd": 2, "teesra": 2,
        "4": 3, "fourth": 3, "4th": 3,
    }
    target_idx = idx_map.get(sel)

    # Path 1: CDP YouTube tab
    if _cdp_alive():
        pw = None
        try:
            pw, browser = _connect_cdp_with_backoff()
            for ctx in browser.contexts:
                for page in ctx.pages:
                    if "youtube.com" in page.url.lower():
                        items = page.evaluate(
                            """() => {
                                const els = Array.from(document.querySelectorAll(
                                    'ytd-rich-item-renderer a#video-title-link, ytd-compact-video-renderer a#video-title, ytd-video-renderer a#video-title'
                                ));
                                return els.slice(0, 12).map((el, i) => ({
                                    i,
                                    title: (el.innerText || el.getAttribute('title') || '').trim(),
                                    href: el.href || ''
                                })).filter(x => x.title && x.href);
                            }"""
                        )
                        if items:
                            chosen = None
                            if target_idx is not None and target_idx < len(items):
                                chosen = items[target_idx]
                            else:
                                for it in items:
                                    if sel in it["title"].lower():
                                        chosen = it
                                        break
                                if chosen is None and target_idx is None:
                                    chosen = items[1] if len(items) > 1 and ("niche" in sel or "neeche" in sel) else items[0]
                            page.bring_to_front()
                            page.goto(chosen["href"], wait_until="domcontentloaded", timeout=15000)
                            return f"Playing YouTube video: {chosen['title']}"
        except Exception:
            pass
        finally:
            if pw is not None:
                try:
                    pw.stop()
                except Exception:
                    pass

    # Path 2: UIA + WinRT OCR fallback on normal Brave / YouTube PWA window
    try:
        import uiautomation as auto
        import pyautogui
        pyautogui.FAILSAFE = False
        from . import app_registry, screen_reader

        wins = app_registry._find_windows("youtube")
        if not wins:
            return "YouTube window screen par nahi mila."
        app_registry.switch_to_window(wins[0][1])
        time.sleep(0.2)
        with auto.UIAutomationInitializerInThread():
            fg = auto.GetForegroundControl()
            root = fg.DocumentControl(searchDepth=8)
            if not root.Exists(0.5):
                root = fg
            links = []
            for ctrl, _ in auto.WalkTree(root, maxDepth=24):
                if getattr(ctrl, "ControlTypeName", "") == "HyperlinkControl":
                    name = (getattr(ctrl, "Name", "") or "").strip()
                    rect = ctrl.BoundingRectangle
                    if (
                        len(name) >= 12
                        and rect
                        and rect.width() > 40
                        and rect.top > 130
                        and not any(skip in name.lower() for skip in ("skip navigation", "sign in", "youtube home", "shorts", "subscriptions"))
                    ):
                        links.append((name, ctrl, rect))
                        if len(links) >= 12:
                            break
            if links:
                chosen_name, chosen_ctrl, chosen_rect = (
                    links[target_idx]
                    if target_idx is not None and target_idx < len(links)
                    else next(
                        ((n, c, r) for n, c, r in links if sel in n.lower()),
                        links[1 if ("niche" in sel or "neeche" in sel) and len(links) > 1 else 0],
                    )
                )
                try:
                    chosen_ctrl.GetInvokePattern().Invoke()
                except Exception:
                    pyautogui.click(chosen_rect.xcenter(), chosen_rect.ycenter())
                return f"Clicked YouTube video: {chosen_name[:70]}"
        return "YouTube screen par clickable video recommendations nahi mile."
    except Exception as exc:
        return f"YouTube recommendation click error: {exc}"


def _navigate_existing_domain(domain: str, url: str) -> bool:
    """If a Brave tab matching `domain` is already open, reuse & navigate it instead of opening a new tab."""
    if not _cdp_alive():
        return False
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(_CDP_BASE)
            for ctx in browser.contexts:
                for page in ctx.pages:
                    if domain in page.url.lower():
                        page.bring_to_front()
                        page.goto(url, wait_until="domcontentloaded", timeout=15000)
                        return True
    except Exception:
        pass
    return False


def open_url(url: str, reuse_domain: str = "") -> str:
    """Open a URL in Brave CDP, optionally reusing an existing tab for `reuse_domain`."""
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    if reuse_domain and _navigate_existing_domain(reuse_domain.lower(), url):
        return f"Updated existing {reuse_domain} tab in Brave: {url}"
    if ensure_brave_cdp():
        try:
            requests.put(f"{_CDP_BASE}/json/new?{urllib.parse.quote(url, safe=':/?&=')}", timeout=2.0)
            return f"Opened in Brave CDP: {url}"
        except Exception:
            pass
    if BRAVE_PATH:
        subprocess.Popen([BRAVE_PATH, url])
    else:
        os.startfile(url)
    return f"Opened in Brave: {url}"


def search_google(query: str) -> str:
    return open_url(f"https://www.google.com/search?q={urllib.parse.quote_plus(query)}")


class ExtensionNotAvailable(RuntimeError):
    """Raised when the MV3 Brave extension backend is not yet installed/connected."""


_YT_RESOLVE_CACHE: dict[str, tuple[str, str, str]] = {}
_YT_RESOLVE_LOCK = threading.Lock()
_YT_RESOLVE_MAX = 64

# Candidate count per search.  Measured on this machine, asking yt-dlp for 5
# results instead of 1 costs ~0.1 s (1.8 s vs 1.9 s) and fixes queries where the
# literal first hit is the wrong language/upload: "tum hi ho" and "hanuman
# chalisa" both resolved to unrelated videos with ytsearch1.
_YT_SEARCH_CANDIDATES = 5

# Words that carry no identity in a song title.  Dropped before matching so
# "kesariya song" and "believer lyrics" are judged on the song name alone.
_YT_STOPWORDS = frozenset(
    {
        "the", "a", "an", "of", "and", "or", "in", "on", "to", "for", "with",
        "song", "songs", "video", "videos", "full", "official", "music", "audio",
        "lyrics", "lyrical", "lyric", "ft", "feat", "featuring", "hd", "4k", "8k",
        "remix", "version", "original", "new", "best", "hits", "playback",
        "singing", "cover", "live", "from", "movie", "film",
    }
)

# Minimum fraction of significant query words that must appear as whole words in
# the resolved title.  Measured against real resolutions: every genuine query
# scores 1.0, and the reported wrong-song case scores 0.0.  0.5 leaves room for
# one dropped word without ever accepting a title that shares no whole word.
_YT_MATCH_MIN = 0.5


def _yt_match_score(query: str, title: str) -> float:
    """Fraction of the query's significant words present in the title, whole-word.

    Fuzzy ratios cannot do this job.  Measured on real data:
    ``partial_ratio("keiserie", "ASMR OSAKA metro 400 Keiseries Live")`` is 88,
    exactly what ``partial_ratio("kesariya", "Kesariya - Brahmastra ...")``
    scores, so a fuzzy threshold either rejects correct songs or accepts
    "Keiseries".  Whole-word containment separates them cleanly: "keiserie" is
    not the word "keiseries", so no query word matches and the score is 0.0.

    Returned value is 0.0..1.0.  An empty/stopword-only query returns 1.0 so the
    caller falls back to trusting the search rank rather than rejecting it.
    """
    if not (query or "").strip():
        return 1.0
    q_words = [w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) > 1]
    significant = [w for w in q_words if w not in _YT_STOPWORDS]
    if not significant:
        return 1.0
    t_words = set(w for w in re.findall(r"[a-z0-9]+", (title or "").lower()))
    hits = sum(1 for w in significant if w in t_words)
    return hits / len(significant)



def _resolve_youtube_video(query: str) -> tuple[str, str, str]:
    """Resolve query -> (video_id, title, channel) with zero UI.

    Phase 3: results are memoised (bounded). Search costs ~2.5-3 s via yt-dlp
    when no YouTube API key is configured, and "play Kesariya" is repeated often,
    so a repeat must not pay that cost again.

    Phase 9: several candidates are fetched and the one whose title actually
    contains the query's words wins, instead of trusting the literal first hit.
    Measured bugs this fixes: ``ytsearch1:keiserie`` -> "ASMR OSAKA metro 400
    Keiseries Live"; ``ytsearch1:tum hi ho`` and ``ytsearch1:hanuman chalisa``
    both returned unrelated videos.
    """
    from . import secrets_mgr

    key_q = " ".join((query or "").lower().split())
    if key_q:
        with _YT_RESOLVE_LOCK:
            hit = _YT_RESOLVE_CACHE.get(key_q)
        if hit:
            return hit

    api_key = secrets_mgr.get_secret("YOUTUBE_API_KEY") or YOUTUBE_API_KEY
    candidates: list[tuple[str, str, str]] = []

    if api_key:
        try:
            r = requests.get(
                "https://www.googleapis.com/youtube/v3/search",
                params={
                    "part": "snippet",
                    "q": query,
                    "type": "video",
                    "maxResults": _YT_SEARCH_CANDIDATES,
                    "key": api_key,
                },
                timeout=5.0,
            )
            for it in r.json().get("items", []):
                vid = (it.get("id") or {}).get("videoId") or ""
                if not vid:
                    continue
                sn = it.get("snippet") or {}
                candidates.append(
                    (
                        vid,
                        (sn.get("title") or "").strip(),
                        (sn.get("channelTitle") or "").strip(),
                    )
                )
        except Exception as exc:  # noqa: BLE001 - fall through to yt-dlp
            from .events import LOG

            LOG.warning(f"YouTube API search failed ({exc}); using yt-dlp.")

    if not candidates:
        import yt_dlp

        opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "noplaylist": True}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch{_YT_SEARCH_CANDIDATES}:{query}", download=False)
            for e in (info or {}).get("entries") or []:
                vid = str(e.get("id") or "")
                if not vid:
                    continue
                candidates.append(
                    (
                        vid,
                        str(e.get("title") or "").strip(),
                        str(e.get("channel") or e.get("uploader") or "").strip(),
                    )
                )

    # Pick the best-matching candidate.  Ties keep search rank (stable max).
    result: tuple[str, str, str] = ("", "", "")
    if candidates:
        result = max(candidates, key=lambda c: _yt_match_score(query, c[1]))

    if key_q and result[0]:
        with _YT_RESOLVE_LOCK:
            if len(_YT_RESOLVE_CACHE) >= _YT_RESOLVE_MAX:
                _YT_RESOLVE_CACHE.pop(next(iter(_YT_RESOLVE_CACHE)))
            _YT_RESOLVE_CACHE[key_q] = result
    return result


def open_in_pwa(pwa: str, url: str, backend: str = "deeplink_spawn") -> tuple[int, list[int], str]:
    """Open `url` in a Brave PWA via 'extension_navigate' or 'deeplink_spawn'."""
    from . import config, ext_bridge, pwa_identity, smtc

    key = pwa.lower().strip()
    pwas = pwa_identity.discover_pwas()
    info = pwas.get(key)
    if not info:
        raise RuntimeError(f"PWA '{pwa}' not found in discovered Brave PWAs.")

    if backend == "extension_navigate":
        if not ext_bridge.is_connected():
            raise ExtensionNotAvailable("MV3 extension bridge is not connected.")
        res = ext_bridge.send_command("navigate", {"site": key, "url": url}, timeout=5.0)
        if not res.get("ok"):
            raise ExtensionNotAvailable(res.get("error", "Extension navigate failed"))
        target = pwa_identity.pick_target_window(key)
        return int(target["hwnd"]) if target else 0, [], info["aumid"]
    if backend != "deeplink_spawn":
        raise ValueError(f"Unknown PWA backend: {backend}")

    # Pause any PLAYING SMTC session belonging to this PWA (and optionally Spotify)
    for sess in pwa_identity.map_smtc_sessions():
        if sess["status"] != "PLAYING":
            continue
        if sess["pwa"] == key or (config.PAUSE_OTHER_MEDIA and sess["pwa"] == "spotify"):
            smtc.control_aumid_smtc(sess["source_aumid"], "pause")

    prev_spawned = pwa_identity.get_spawned_windows(key)
    before_hwnds = {w["hwnd"] for w in pwa_identity.list_windows(key)}
    cmd = [*info["launch_cmd"], f"--app-launch-url-for-shortcuts-menu-item={url}"]
    subprocess.Popen(cmd)

    def _detect_new():
        for w in pwa_identity.list_windows(key):
            if w["hwnd"] not in before_hwnds:
                return w["hwnd"]
        return None

    new_hwnd = pwa_identity.wait_until(_detect_new, timeout=6.0, interval=0.15)
    if new_hwnd:
        pwa_identity.record_spawned_window(key, new_hwnd)
    return int(new_hwnd or 0), prev_spawned, info["aumid"]


# A real media timecode in the player bar, e.g. "0:00 / 2:52".
_YT_TIMECODE_RE = re.compile(r"(\d{1,2}):(\d{2})\s*/\s*(\d{1,2}):(\d{2})")

# Measured on this machine: after clicking the matching search result the watch
# page paints its player in ~2-4 s (the old 7.5 s success budget then expired just
# before audio began at ~11 s, so a correct play was reported as a failure and a
# second window was spawned).  So a click only has to *navigate* within this
# window; audio is confirmed in the background by `_confirm_youtube_playback`.
_YT_NAVIGATE_WAIT_S = 4.0
_YT_PLAY_CONFIRM_S = 25.0


def _youtube_ocr_lines() -> list[dict]:
    """OCR lines for the active window, or [] when OCR is unavailable."""
    try:
        from . import screen_reader

        return screen_reader.find_ocr_lines_in_active_window()
    except Exception as exc:  # noqa: BLE001 - OCR is best-effort, never fatal
        from .events import LOG

        LOG.info(f"YOUTUBE_SEARCH: OCR unavailable ({type(exc).__name__})")
        return []


def _youtube_find_search_box(lines: list[dict]) -> Optional[dict]:
    """Locate YouTube's search field in OCR output.

    The field's text is not stable: it reads "Search" on the home page, "Q
    kesariya" once it holds a query, and the placeholder disappears entirely on a
    watch page.  Matching only the literal word "Search" is why a second request
    found no box and typed into the page instead.  Geometry is the stable part.
    """
    for ln in lines:
        text = (ln.get("text") or "").strip()
        low = text.lower().strip("q ").strip()
        if low in ("search", "search youtube"):
            return ln
    for ln in lines:
        y, x = int(ln.get("y") or 0), int(ln.get("x") or 0)
        if 190 <= y <= 265 and 340 <= x <= 1300:
            text = (ln.get("text") or "").strip().lower()
            if text and text not in ("youtube", "create", "+ create", "q create"):
                return ln
    return None


def _youtube_search_box_text(lines: list[dict]) -> Optional[str]:
    """Text currently inside YouTube's header search field, or None.

    The field is found by geometry, not by its placeholder: on a home page it
    reads "Search", but once it holds text it reads e.g. "Q kesariya", so matching
    the literal word "Search" made the box invisible on every later request.
    Measured on this machine the field sits in the header band (y ~190-265) in the
    x range ~340-1300.
    """
    for ln in lines:
        text = (ln.get("text") or "").strip()
        if 190 <= int(ln.get("y") or 0) <= 265 and 340 <= int(ln.get("x") or 0) <= 1300:
            low = text.lower()
            if not text or low in ("youtube", "q create", "+ create", "create"):
                continue
            if low.startswith("q"):
                text = text[1:].strip()
            return text
    return None


def _youtube_on_results_page(lines: list[dict], query: str) -> bool:
    """True when the page is a results list for exactly `query`.

    Measured: the results page always shows the filter chips (All / Shorts /
    Watched / Videos) and its header field holds the submitted query, while a
    watch page has a player timecode instead.  Both conditions together are what
    distinguishes "search succeeded" from "still typing on the old page".
    """
    if _youtube_timecode_present(lines):
        return False
    q = _normalize_search_text(query)
    header = _youtube_search_box_text(lines) or ""
    if not _youtube_texts_match(header, q):
        return False
    chips = {(_word_only(ln["text"])) for ln in lines}
    return "all" in chips and ("shorts" in chips or "watched" in chips)


def _word_only(text: str) -> str:
    import re as _re

    return " ".join(_re.findall(r"[a-z]+", (text or "").lower())).strip()


def _youtube_submit_search(query: str, yt_aumid: str, ocr_fn, pyautogui_mod) -> tuple[bool, str]:
    """Type `query` into the header field and submit it, verifying every step.

    Measured failures this replaces (all seen on this machine):

    * the field keeps the previous query, so typing appended and YouTube searched
      "kesariyadespacito";
    * YouTube highlights an autocomplete suggestion and a bare Enter accepts it, so
      "kesariya" became "kesariya slowed reverb" / "kesari lala song";
    * Escape does not reliably dismiss that list;
    * OCR-like keystroke timing is not repeatable, so any single attempt can land
      in the wrong place.

    So each attempt pastes the query (clipboard paste is exact, unlike per-key
    typing), verifies the field really holds it, submits, then verifies the results
    page really belongs to that query.  A failed verification retries instead of
    silently searching for something else.
    """
    import pyperclip

    from .events import LOG

    wanted = _normalize_search_text(query)
    last_detail = "search box nahi mila"
    for attempt in range(1, 4):
        lines = ocr_fn()
        box = _youtube_find_search_box(lines)
        if box:
            from . import focus_guard

            ok_c, msg_c = focus_guard.guarded_click(
                int(box["x"]), int(box["y"]), yt_aumid, pwa_key="youtube"
            )
            if not ok_c:
                return False, msg_c
            time.sleep(0.25)
        else:
            pyautogui_mod.press("/")
            time.sleep(0.45)

        pyautogui_mod.hotkey("ctrl", "a")
        time.sleep(0.08)
        pyautogui_mod.press("delete")
        time.sleep(0.12)

        try:
            pyperclip.copy(query)
        except Exception:  # noqa: BLE001 - clipboard may be locked
            pyautogui_mod.typewrite(query, interval=0.02)
        else:
            pyautogui_mod.hotkey("ctrl", "v")
        time.sleep(0.45)

        typed = _youtube_search_box_text(ocr_fn()) or ""
        if not _youtube_texts_match(typed, query):
            last_detail = f"box mein {typed[:30]!r} tha, {query!r} nahi"
            LOG.warning(
                "YOUTUBE_SEARCH attempt %d: box holds %r, wanted %r", attempt, typed[:40], query
            )
            # Clear and try again rather than submitting the wrong query.
            pyautogui_mod.hotkey("ctrl", "a")
            pyautogui_mod.press("delete")
            time.sleep(0.2)
            continue

        # Match the exact text first so Enter cannot accept a suggestion.
        pyautogui_mod.press("enter")
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            current = ocr_fn()
            if _youtube_on_results_page(current, query):
                LOG.info("YOUTUBE_SEARCH results for %r after attempt %d", query, attempt)
                return True, "ok"
            time.sleep(0.4)

        last_detail = "results page nahi aayi"
        LOG.warning("YOUTUBE_SEARCH attempt %d: no results page for %r", attempt, query)

    return False, last_detail

    """Text currently inside YouTube's header search field, or None.

    The field is found by geometry, not by its placeholder: on a home page it
    reads "Search", but once it holds text it reads e.g. "Q kesariya", so matching
    the literal word "Search" made the box invisible on every later request.
    Measured on this machine the field sits in the header band (y ~200-260) in the
    x range ~350-1300.
    """
    for ln in lines:
        text = (ln.get("text") or "").strip()
        if 190 <= int(ln.get("y") or 0) <= 265 and 340 <= int(ln.get("x") or 0) <= 1300:
            low = text.lower()
            if not text or low in ("youtube", "q create", "+ create", "create"):
                continue
            if low.startswith("q"):
                text = text[1:].strip()
            return text
    return None


def _normalize_search_text(text: str) -> str:
    return " ".join((text or "").lower().split())


def _youtube_texts_match(a: str, b: str, min_ratio: float = 82.0) -> bool:
    """Compare two OCR-read strings, tolerating OCR's character errors.

    Measured: the header field read back as "kesariyd" for the typed "kesariya"
    and "despacitd" for "despacito" — the trailing 'a' comes out as 'd'.  An exact
    comparison rejected a perfectly correct search and fell back to spawning a new
    window, so the check must tolerate small OCR noise while still rejecting a
    different query ("kesariya slowed reverb" scores far below this threshold).

    This tolerance is only for reading our own typed text back off the screen.  It
    is NOT used to decide whether a video matches a request — that stays exact
    whole-word matching, because fuzzy scoring measured 88 for the wrong song.
    """
    from rapidfuzz import fuzz

    na, nb = _normalize_search_text(a), _normalize_search_text(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    return fuzz.ratio(na, nb) >= min_ratio


def _youtube_timecode_present(lines: list[dict]) -> bool:
    return any(_YT_TIMECODE_RE.search((ln.get("text") or "").replace(" ", "")) for ln in lines)


# Any line at or above this y is chrome, not a result.  Measured on a 1275x1056
# client area: the header band sits at y 184-240 and the filter chips at y ~308,
# while the first result row starts at y ~360.
_YT_RESULTS_TOP_Y = 330


def _youtube_results_floor(lines: list[dict]) -> int:
    """y below which a line cannot be a search result.

    Anchored on the filter chips ("All / Shorts / Videos"), which the results page
    always shows just above its first row.  Using the chips instead of a constant
    keeps this correct if the window is resized or the page adds a banner.
    """
    for ln in lines:
        word = _word_only(ln.get("text"))
        if word == "all":
            return int(ln.get("y") or 0) + 25
    return _YT_RESULTS_TOP_Y


def _youtube_pick_result(lines: list[dict], title: str) -> Optional[dict]:
    """Pick the OCR line that best names the resolved video.

    Measured: clicking by this score opened the correct video ("Kesariya -
    Brahmastra ..."), while a bare Enter after the search only focused the box.
    Lines with fewer than three words are skipped so a stray fragment cannot win.
    """
    import re as _re

    def words(text: str) -> set[str]:
        return {w for w in _re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 1}

    target = words(title)
    if not target:
        return None
    # The search field echoes the query and always "matches" the video title.
    # Measured: clicking that echo navigated nowhere while the previous song kept
    # playing.  Position is what excludes it — the header field sits above the
    # filter chips (y 184-240 vs chips at 308), so `floor` already rules it out
    # without rejecting a real result whose card title happens to equal the query.
    floor = _youtube_results_floor(lines)
    best: Optional[dict] = None
    best_score = 0.0
    for ln in lines:
        if int(ln.get("y") or 0) < floor:
            continue
        w = words(ln["text"])
        if len(w) < 3:
            continue
        score = len(w & target) / len(w)
        if score > best_score:
            best_score = score
            best = ln
    # Below 0.5 the line shares less than half its words with the video we meant
    # to play, which in practice means it is a different video or a sidebar.
    return best if best_score >= 0.5 else None


def _youtube_search_in_window(query: str, yt_aumid: str, expected_title: str = "") -> tuple[bool, str]:
    """Search and play `query` inside the *existing* YouTube PWA window.

    Why this exists (measured bug): every `play_youtube` call used
    ``--app-launch-url-for-shortcuts-menu-item``, which **creates a new window**
    instead of navigating the open one.  Measured on this machine, with one
    window open, asking for a second video produced 2 windows; a third produced
    3.  Over a day of use that is a screen full of YouTube windows, which is
    exactly what the user reported.

    The flow below is the one that actually worked, measured step by step:

    1. a PWA window has no omnibox, so Ctrl+L does nothing (title and OCR
       unchanged after Ctrl+L);
    2. YouTube's ``/`` shortcut is *not* reliable either: measured, it left focus
       on the page, so the query was typed nowhere and a Ke$ha search appeared;
    3. clicking the OCR-detected search box, typing, and pressing Enter opens the
       results page for the right query — but only after Escape closes YouTube's
       autocomplete list, because a bare Enter accepts the highlighted suggestion
       (measured: "kesariya" became "kesariya slowed reverb");
    4. a second Enter does **not** open the result (focus is still in the search
       box); clicking the result line whose text matches the resolved title
       navigates the same window to the correct video;
    5. YouTube then starts that video on its own after ~11 s on this machine, so
       the player appearing is the success signal and playback is confirmed in
       the background by ``_confirm_youtube_playback``.  Pressing ``k`` was
       measured to *pause* an already-playing video, so it is not used.

    Every click and keypress goes through the focus guard, so nothing is typed
    into whatever window happens to be in front.  Returns ``(played, message)``;
    ``played`` means the right watch page is open in the same window.
    """
    import pyautogui

    from . import focus_guard, pwa_identity, smtc
    from .events import LOG

    ok, msg = focus_guard.ensure_foreground_aumid(yt_aumid, pwa_key="youtube")
    if not ok:
        return False, msg

    target = pwa_identity.pick_target_window("youtube")
    if not target:
        return False, "youtube window nahi mila"

    # `list_windows` carries no rect, so read one from the HWND after DPI
    # awareness is set (otherwise coordinates are virtualised at 125% scaling).
    import win32gui

    pwa_identity.enable_per_monitor_dpi()
    try:
        left, top, right, bottom = win32gui.GetClientRect(target["hwnd"])
        width, height = right - left, bottom - top
    except Exception as exc:  # noqa: BLE001 - fall back to a centre click
        LOG.info(f"YOUTUBE_SEARCH: GetClientRect failed ({type(exc).__name__})")
        width = height = 0

    if width > 0 and height > 0:
        from ctypes import byref, windll
        from ctypes.wintypes import POINT

        pt = POINT(0, 0)
        windll.user32.ClientToScreen(target["hwnd"], byref(pt))
        cx, cy = int(pt.x + width / 2), int(pt.y + height / 2)
        ok_c, msg_c = focus_guard.guarded_click(cx, cy, yt_aumid, pwa_key="youtube")
        if not ok_c:
            return False, msg_c
        time.sleep(0.2)

    if not pwa_identity.is_foreground_aumid(yt_aumid):
        return False, "window focus nahi mila"

    # --- 1-2. Type the query and submit it, verifying every step --------------
    # See `_youtube_submit_search`: the field keeps old text and YouTube accepts its
    # autocomplete suggestion on Enter, which measured as "kesariya" searching for
    # "kesariya slowed reverb" and "kesari lala song".  Pasting + verifying the box
    # contents is what makes the submitted query the one the user asked for.
    submitted, submit_detail = _youtube_submit_search(query, yt_aumid, _youtube_ocr_lines, pyautogui)
    if not submitted:
        return False, submit_detail

    # --- 3. Click the result that matches the video we resolved ---------------
    # `_youtube_submit_search` already verified that this is the results page for
    # exactly `query`, so scanning for the matching result here is safe.
    expected = expected_title or query
    started_playing = ""
    player_seen = False
    opened = False

    # Two click attempts: measured, a correct result line sometimes opens the
    # video and sometimes leaves the results list on screen (the click lands while
    # the row is still animating).  Re-picking after a failed navigation is what
    # turns that into a retry instead of a spurious window spawn.
    for attempt in (1, 2):
        result: Optional[dict] = None
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            current = _youtube_ocr_lines()
            if _youtube_timecode_present(current):
                break
            result = _youtube_pick_result(current, expected)
            if result:
                break
            time.sleep(0.5)

        if not result:
            # `_youtube_submit_search` proved the results page is open, but no OCR
            # line names the video.  Pressing Enter does NOT open anything (focus
            # is still in the search box — measured), so this is a real failure and
            # the caller falls back to opening the exact watch URL.
            LOG.warning("YOUTUBE_SEARCH: results page for %r but no matching result line", query)
            return False, "search hui par matching video nahi mila"

        if not pwa_identity.is_foreground_aumid(yt_aumid):
            LOG.warning("YOUTUBE_SEARCH ABORTED: focus lost before opening the result.")
            return False, "window focus nahi mila"
        ok_c, msg_c = focus_guard.guarded_click(
            int(result["x"]), int(result["y"]), yt_aumid, pwa_key="youtube"
        )
        if not ok_c:
            return False, msg_c
        LOG.info(
            "YOUTUBE_SEARCH attempt %d clicked result %r at (%d,%d)",
            attempt, result["text"][:50], int(result["x"]), int(result["y"]),
        )

        # Wait for the click to actually navigate.  A results page has no player,
        # so a timecode appearing is proof; a title card click leaves the chips on
        # screen and needs another try.
        nav_deadline = time.monotonic() + _YT_NAVIGATE_WAIT_S
        while time.monotonic() < nav_deadline:
            state = smtc.get_aumid_session_state(yt_aumid)
            if state.get("found") and state.get("is_playing"):
                title_now = (state.get("title") or "").strip()
                if _yt_match_score(expected, title_now) >= _YT_MATCH_MIN:
                    started_playing = title_now
                    break
            if _youtube_timecode_present(_youtube_ocr_lines()):
                player_seen = True
                break
            time.sleep(0.4)

        if started_playing or player_seen:
            opened = True
            break
        LOG.warning("YOUTUBE_SEARCH attempt %d did not navigate; retrying", attempt)

    if opened and started_playing:
        LOG.info("YOUTUBE_SEARCH in-window played %r", started_playing[:60])
    elif opened:
        LOG.info("YOUTUBE_SEARCH player open for %r; playback confirms in background", expected[:50])
    return (True, started_playing or expected) if opened else (False, "result click se video khuli nahi")


def _confirm_youtube_playback(yt_aumid: str, expected_title: str) -> None:
    """Background confirmation that the opened video really started.

    Runs after the user already has a reply, so it costs no latency.  YouTube
    needs ~11 s on this machine before it starts, and a pre-roll can hold a
    different title for a few seconds, so this waits patiently and then logs one
    honest line.  It never presses keys: by this point the page is playing on its
    own, and an extra "k" would pause it.
    """
    from . import smtc
    from .events import LOG

    deadline = time.monotonic() + _YT_PLAY_CONFIRM_S
    last_title = ""
    while time.monotonic() < deadline:
        state = smtc.get_aumid_session_state(yt_aumid)
        if state.get("is_playing"):
            last_title = (state.get("title") or "").strip()
            score = _yt_match_score(expected_title, last_title)
            if score >= _YT_MATCH_MIN:
                LOG.info(
                    "YOUTUBE_SEARCH confirmed playing %r (match=%.2f)",
                    last_title[:60], score,
                )
            else:
                LOG.warning(
                    "YOUTUBE_SEARCH played a different title %r (match=%.2f) for %r",
                    last_title[:60], score, expected_title[:40],
                )
            return
        time.sleep(1.0)
    LOG.warning(
        "YOUTUBE_SEARCH could not confirm playback within %.0fs (last title=%r)",
        _YT_PLAY_CONFIRM_S, last_title[:50],
    )


def _focus_guarded_youtube_ocr_play(yt_aumid: str) -> bool:
    """Focus-guarded OCR fallback when SMTC autoplay fails; never types blindly."""
    from . import focus_guard, screen_reader
    from .events import LOG

    ok, _ = focus_guard.ensure_foreground_aumid(yt_aumid, pwa_key="youtube", timeout=1.5)
    if not ok:
        LOG.warning("FALLBACK_OCR ABORTED: window focus nahi mila (YouTube PWA).")
        return False
    LOG.warning("FALLBACK_OCR: Attempting focus-guarded YouTube play click.")
    for ln in screen_reader.find_ocr_lines_in_active_window():
        if "play" in ln["text"].lower():
            ok_c, _ = focus_guard.guarded_click(ln["x"], ln["y"], yt_aumid, pwa_key="youtube")
            if ok_c:
                return True
    ok_p, _ = focus_guard.guarded_press("k", yt_aumid, pwa_key="youtube")
    return ok_p


def play_youtube_video(query: str, verify_sec: float = 8.0) -> str:
    """Play a YouTube query, reusing the open PWA window instead of spawning one.

    Two measured bugs drove this rewrite:

    1. **Window accumulation.** Every call used
       ``--app-launch-url-for-shortcuts-menu-item``, which creates a *new* window
       rather than navigating the existing one.  Measured here: one window open,
       ask for a second video -> 2 windows; a third -> 3.  `open_in_pwa`'s
       ``_detect_new`` loop therefore always "succeeded" by finding the window it
       had just created, which is why the bug was invisible in the logs.

    2. **Blind trust in search.** ``yt-dlp ytsearch1:`` returns the literal first
       hit, so the misspelled "keiserie" resolved to
       "ASMR OSAKA metro 400 Keiseries Live" and the user heard the wrong thing.
       The title check existed but only logged a warning; it did not reject.

    New behaviour:

    * search several candidates and pick the one whose title contains the query's
      words, instead of trusting the first hit;
    * if a YouTube window is already open, search and play **inside it**
      (``_youtube_search_in_window``), which is what a person would do;
    * only spawn a window when none exists, or when in-window search cannot
      confirm playback;
    * reject a resolved video that shares no whole word with the query, so a bad
      search reports "nahi mila" instead of playing something unrelated.

    The rejection deliberately does *not* use a fuzzy ratio.  Measured on real
    data, ``partial_ratio("keiserie", "...Keiseries...")`` is 88 — the same
    score a correct "kesariya" match gets — so a fuzzy threshold cannot tell
    them apart.  Whole-word containment scores the wrong one 0.0.
    """
    from rapidfuzz import fuzz
    from . import pwa_identity, smtc
    from .events import LOG

    vid, title, channel = _resolve_youtube_video(query)
    if not vid:
        return f"YouTube par '{query}' ke liye koi video nahi mila."

    match = _yt_match_score(query, title)
    if match < _YT_MATCH_MIN:
        LOG.warning(
            "play_youtube: rejecting weak search match query=%r title=%r whole_word=%.2f",
            query, title[:60], match,
        )
        return (
            f"YouTube par '{query}' ka theek match nahi mila "
            f"(mila: {title[:60]}). Poora naam bolo ya spelling sudharo."
        )

    watch_url = f"https://www.youtube.com/watch?v={vid}"

    # Read the AUMID off a live window first: `discover_pwas()` parses Brave's
    # Start Menu shortcuts through COM and measured 1.82 s cold on this machine,
    # while `list_windows()` is ~1 ms and already carries the AUMID.  If YouTube
    # is open, that is the fast path and no discovery is needed at all.
    existing = pwa_identity.list_windows("youtube")
    yt_aumid = str(existing[0].get("aumid") or "") if existing else ""
    if not yt_aumid:
        yt_aumid = (pwa_identity.discover_pwas().get("youtube") or {}).get("aumid", "")

    # --- Path 1: reuse the open window with an in-page search -------------------
    if existing and yt_aumid:
        played, detail = _youtube_search_in_window(query, yt_aumid, expected_title=title)
        if played:
            # Confirm playback off the calling thread so the reply is immediate:
            # YouTube needs ~11 s to start on this machine.
            threading.Thread(
                target=_confirm_youtube_playback,
                args=(yt_aumid, title),
                name="yt-play-confirm",
                daemon=True,
            ).start()
            return f"YouTube par '{detail or title}' chala rahi hoon."
        LOG.warning("play_youtube: in-window search failed (%s); falling back to a new window", detail)

    # --- Path 2: spawn (only when nothing is open, or reuse failed) ------------
    from . import ext_bridge

    backend = "extension_navigate" if ext_bridge.is_connected() else "deeplink_spawn"
    new_hwnd, prev_spawned, spawned_aumid = open_in_pwa("youtube", watch_url, backend=backend)
    if spawned_aumid:
        yt_aumid = spawned_aumid

    def _confirm() -> None:
        """Best-effort: nudge playback, verify the title, close old windows."""
        try:
            def _is_playing_expected():
                st = smtc.get_aumid_session_state(yt_aumid)
                if st.get("found") and st.get("is_playing"):
                    return st
                return None

            st = pwa_identity.wait_until(_is_playing_expected, timeout=min(4.0, verify_sec), interval=0.25)
            if not st:
                smtc.control_aumid_smtc(yt_aumid, "play")
                st = pwa_identity.wait_until(
                    _is_playing_expected, timeout=min(3.0, verify_sec / 2), interval=0.25
                )
            if not st:
                st = smtc.get_aumid_session_state(yt_aumid)
            actual_raw = (st.get("title") or "").strip()
            actual_clean = re.sub(r"\s*-\s*YouTube\s*$", "", actual_raw, flags=re.I).strip()
            if actual_clean:
                score = max(
                    fuzz.token_set_ratio(title.lower(), actual_clean.lower()),
                    fuzz.partial_ratio(title.lower(), actual_clean.lower()),
                )
                if score < 55:
                    LOG.warning(
                        "play_youtube: expected %r but YouTube shows %r (score=%.0f)",
                        title, actual_clean, score,
                    )
                else:
                    LOG.info("play_youtube: confirmed playing %r", actual_clean)

            for old_h in prev_spawned:
                if old_h != new_hwnd and pwa_identity.close_window_if_spawned(old_h):
                    LOG.info("play_youtube: closed previous spawned window %s", old_h)
        except Exception as exc:  # noqa: BLE001 - background task must not crash the app
            LOG.warning(f"play_youtube background confirmation failed: {exc}")

    threading.Thread(target=_confirm, name="BugguYTConfirm", daemon=True).start()
    return f"YouTube par '{title}' ({channel}) chala rahi hoon."


def play_youtube(query: str) -> str:
    """Backwards-compatible alias for :func:`play_youtube_video`."""
    return play_youtube_video(query)


def open_web_app(app_name: str, query: str = "") -> str:
    """Open apps from system shortcuts first (YouTube/Spotify/WhatsApp), then Brave URLs."""
    name = app_name.lower().strip()
    if name == "whatsapp":
        os.startfile("whatsapp:")
        return "Opened WhatsApp desktop app."
    if name == "spotify":
        from . import app_registry

        res = app_registry.launch_registered_app("spotify")
        if res:
            return res
        os.startfile("spotify:")
        return "Opened Spotify app."
    if name == "youtube":
        if query:
            return play_youtube(query)
        from . import app_registry

        res = app_registry.launch_registered_app("youtube")
        if res:
            return res

    urls = {
        "chatgpt": "https://chatgpt.com/",
        "claude": "https://claude.ai/",
        "linkedin": "https://www.linkedin.com/feed/",
        "instagram": "https://www.instagram.com/",
        "youtube": "https://www.youtube.com/",
        "gmail": "https://mail.google.com/",
        "meet": "https://meet.google.com/",
        "google meet": "https://meet.google.com/",
        "gmeet": "https://meet.google.com/",
    }
    if name in ("meet", "google meet", "gmeet"):
        return open_google_meet(query or "", auto_join=bool(query))
    if name == "youtube" and query:
        return play_youtube(query)
    if name == "instagram" and query:
        return open_url(f"https://www.instagram.com/{urllib.parse.quote(query.lstrip('@'))}/")
    if name == "linkedin" and query:
        return open_url(f"https://www.linkedin.com/search/results/all/?keywords={urllib.parse.quote_plus(query)}")
    target = urls.get(name)
    if target:
        return open_url(target)
    return search_google(f"{app_name} {query}".strip())


_MEET_JOIN_TARGETS = (
    "join now",
    "join anyway",
    "join meeting",
    "ask to join",
    "switch here",
    "join",
)
# Never press these while trying to enter a meeting.
_MEET_JOIN_NEGATIVES = (
    "turn off",
    "cancel",
    "leave",
    "deny",
    "sign out",
    "switch account",
    "back",
)


def _meet_join_targets() -> tuple[tuple[str, ...], tuple[str, ...]]:
    return _MEET_JOIN_TARGETS, _MEET_JOIN_NEGATIVES


def open_google_meet(which: str = "", auto_join: bool = True) -> str:
    """Open Google Meet (or saved personal/office G-Meet link) in user's Brave and optionally click Join."""
    from . import app_registry, memory, screen_reader
    import pyautogui
    pyautogui.FAILSAFE = False

    w = (which or "").lower().strip()
    url = ""
    label = "Google Meet"
    if w.startswith("http"):
        url = which.strip()
    elif w:
        key = "gmeet_personal" if "personal" in w else ("gmeet_office" if "office" in w or "work" in w else f"gmeet_{w}")
        rec = memory.search_memories(key, limit=3)
        if rec:
            url = rec[0]["value"].strip()
            label = f"{w} G-Meet"
        else:
            return f"'{w}' G-Meet link abhi save nahi hai. Pehle apna {w} G-Meet link batao toh save kar doon."
    else:
        url = "https://meet.google.com/"

    if BRAVE_PATH:
        subprocess.Popen([BRAVE_PATH, url])
    else:
        os.startfile(url)

    if not auto_join or url.rstrip("/") == "https://meet.google.com":
        return f"Brave mein {label} khol diya hai."

    time.sleep(2.5)
    app_registry.switch_to_window("meet")
    time.sleep(0.3)

    # Poll up to ~10s for the pre-join screen.  Phase 6: the matcher accepts
    # "Join anyway" / "Join meeting" / localised variants instead of three
    # literal OCR strings, and it refuses "Turn off", "Cancel" and "Leave".
    targets, negatives = _meet_join_targets()
    last_diag = "no pre-join screen seen yet"
    for _ in range(8):
        match, diag = screen_reader.click_matching_text(targets, negatives=negatives)
        if match is not None:
            return f"{label} Brave mein khol ke join click kar diya ({match})."
        last_diag = diag
        time.sleep(1.0)

    LOG.info(f"MEET_JOIN: join button not found in 8 polls ({last_diag})")
    return f"Brave mein {label} khol diya hai (Join button abhi screen par nahi mila — 'Join pe click karo' bol sakte ho)."
