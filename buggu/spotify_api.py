"""Spotify Web API controller (OAuth 2.0 PKCE, keyring tokens, Hinglish search, SMTC title verification)."""

import argparse
import base64
import hashlib
import http.server
import os
import re
import secrets
import threading
import time
import urllib.parse
import webbrowser
from typing import Any, Optional

import httpx
from rapidfuzz import fuzz

from . import app_registry, focus_guard, pwa_identity, secrets_mgr, smtc
from .events import LOG

_AUTH_URL = "https://accounts.spotify.com/authorize"
_TOKEN_URL = "https://accounts.spotify.com/api/token"
_API_BASE = "https://api.spotify.com/v1"
_SCOPES = (
    "user-read-playback-state "
    "user-modify-playback-state "
    "user-read-currently-playing "
    "user-read-private"
)

_FILLER_RE = re.compile(
    r"\b(?:ka|ke|ki|koi|ek|gaana|gana|songs?|music|track|play|bajao|chala\s*do|chalao|sunao|on|spotify|par|pe|some|good)\b",
    re.IGNORECASE,
)

_HTTP = httpx.Client(timeout=httpx.Timeout(8.0, connect=2.0))
_CACHED_PRODUCT: Optional[str] = None


def _clean_hinglish_query(query: str) -> str:
    q = _FILLER_RE.sub(" ", (query or "").strip())
    q = " ".join(q.split())
    return q or (query or "").strip()


def _pkce_pair() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(64)).decode("ascii").rstrip("=")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def _save_tokens(data: dict[str, Any]) -> None:
    if data.get("access_token"):
        secrets_mgr.set_secret("SPOTIFY_ACCESS_TOKEN", data["access_token"])
    if data.get("refresh_token"):
        secrets_mgr.set_secret("SPOTIFY_REFRESH_TOKEN", data["refresh_token"])
    expires_in = int(data.get("expires_in", 3600))
    secrets_mgr.set_secret("SPOTIFY_TOKEN_EXPIRES_AT", str(int(time.time()) + expires_in))


def _get_valid_access_token() -> Optional[str]:
    client_id = secrets_mgr.get_secret("SPOTIFY_CLIENT_ID")
    access = secrets_mgr.get_secret("SPOTIFY_ACCESS_TOKEN")
    refresh = secrets_mgr.get_secret("SPOTIFY_REFRESH_TOKEN")
    exp_str = secrets_mgr.get_secret("SPOTIFY_TOKEN_EXPIRES_AT", "0")
    if not client_id or not (access or refresh):
        return None

    try:
        expires_at = int(exp_str or "0")
    except ValueError:
        expires_at = 0

    if access and time.time() < (expires_at - 60):
        return access

    if not refresh:
        return None

    try:
        r = _HTTP.post(
            _TOKEN_URL,
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh,
                "client_id": client_id,
            },
        )
        r.raise_for_status()
        tok = r.json()
        _save_tokens(tok)
        return tok.get("access_token")
    except Exception as exc:
        LOG.warning(f"Spotify token refresh failed: {exc}")
        return None


def authenticate_interactive(client_id: str, port: int = 8888, timeout_sec: int = 120) -> str:
    """Run one-time OAuth 2.0 PKCE browser login and store tokens in Windows Credential Manager."""
    cid = client_id.strip()
    secrets_mgr.set_secret("SPOTIFY_CLIENT_ID", cid)
    redirect_uri = f"http://127.0.0.1:{port}/callback"
    verifier, challenge = _pkce_pair()
    state = secrets.token_urlsafe(16)
    result: dict[str, str] = {}
    done_ev = threading.Event()

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            result["code"] = (qs.get("code") or [""])[0]
            result["state"] = (qs.get("state") or [""])[0]
            result["error"] = (qs.get("error") or [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<h2>Buggu Spotify login complete! You can close this tab.</h2>")
            done_ev.set()

        def log_message(self, format, *args):
            return

    srv = http.server.HTTPServer(("127.0.0.1", port), _Handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        params = urllib.parse.urlencode({
            "client_id": cid,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
            "state": state,
            "scope": _SCOPES,
        })
        webbrowser.open(f"{_AUTH_URL}?{params}")
        if not done_ev.wait(timeout=timeout_sec):
            return "Spotify PKCE login timed out."
    finally:
        srv.shutdown()
        srv.server_close()

    if result.get("error"):
        return f"Spotify login error: {result['error']}"
    if result.get("state") != state or not result.get("code"):
        return "Spotify login state/code mismatch."

    r = _HTTP.post(
        _TOKEN_URL,
        data={
            "grant_type": "authorization_code",
            "code": result["code"],
            "redirect_uri": redirect_uri,
            "client_id": cid,
            "code_verifier": verifier,
        },
    )
    r.raise_for_status()
    _save_tokens(r.json())
    prod = get_account_product(force=True)
    return f"Spotify login successful! Account tier: {prod}."


def _api(method: str, path: str, **kwargs) -> httpx.Response:
    token = _get_valid_access_token()
    if not token:
        raise RuntimeError("SPOTIFY_NOT_AUTHENTICATED")
    headers = kwargs.pop("headers", {})
    headers["Authorization"] = f"Bearer {token}"
    return _HTTP.request(method, f"{_API_BASE}{path}", headers=headers, **kwargs)


def get_account_product(force: bool = False) -> str:
    """Call /v1/me, log `product` (premium/free), and cache for session."""
    global _CACHED_PRODUCT
    if _CACHED_PRODUCT and not force:
        return _CACHED_PRODUCT
    r = _api("GET", "/me")
    if r.status_code == 403:
        if "premium" in r.text.lower():
            _CACHED_PRODUCT = "free"
            LOG.warning("SPOTIFY_ACCOUNT: product=free (Spotify requires Premium for Web API owner)")
            return "free"
        raise PermissionError(f"403 Forbidden on /me: {r.text[:200]}")
    r.raise_for_status()
    prod = (r.json().get("product") or "unknown").lower().strip()
    _CACHED_PRODUCT = prod
    LOG.info(f"SPOTIFY_ACCOUNT: product={prod}")
    return prod


def _search_best_match(query: str) -> tuple[dict[str, Any], dict[str, Any], str]:
    """Search Spotify track/artist/playlist and rank candidates with rapidfuzz."""
    clean_q = _clean_hinglish_query(query)
    r = _api("GET", "/search", params={"q": clean_q, "type": "track,artist,playlist", "limit": 8})
    r.raise_for_status()
    data = r.json()

    candidates: list[tuple[int, dict[str, Any], dict[str, Any], str]] = []
    q_low = clean_q.lower()
    for tr in data.get("tracks", {}).get("items", []):
        if not tr or not tr.get("uri"):
            continue
        artists = ", ".join(a.get("name", "") for a in tr.get("artists", []))
        label = f"{tr.get('name', '')} - {artists}".strip(" -")
        score = max(fuzz.token_set_ratio(q_low, label.lower()), fuzz.partial_ratio(q_low, label.lower())) + 8
        candidates.append((score, tr, {"uris": [tr["uri"]]}, label))

    for ar in data.get("artists", {}).get("items", []):
        if not ar or not ar.get("uri"):
            continue
        name = ar.get("name", "")
        score = fuzz.token_set_ratio(q_low, name.lower())
        candidates.append((score, ar, {"context_uri": ar["uri"]}, name))

    for pl in data.get("playlists", {}).get("items", []):
        if not pl or not pl.get("uri"):
            continue
        name = pl.get("name", "")
        score = fuzz.token_set_ratio(q_low, name.lower()) - 5
        candidates.append((score, pl, {"context_uri": pl["uri"]}, name))

    if not candidates:
        raise LookupError(f"Spotify par '{clean_q}' ke liye koi result nahi mila.")
    candidates.sort(key=lambda x: x[0], reverse=True)
    _, item, payload, label = candidates[0]
    return item, payload, label


def _focus_or_launch_spotify_pwa() -> tuple[Optional[dict[str, Any]], str]:
    """Find & focus Spotify PWA by AUMID; reuse existing window or launch via pwa_identity."""
    pwas = pwa_identity.discover_pwas()
    sp_info = pwas.get("spotify")
    sp_aumid = sp_info["aumid"] if sp_info else ""
    target = pwa_identity.pick_target_window("spotify")
    if target:
        app_registry.switch_to_window(target["title"])
        LOG.info(f"SPOTIFY_WINDOW: Reused existing HWND={target['hwnd']} (aumid={target['aumid']})")
        return target, sp_aumid
    spawned = pwa_identity.launch_pwa("spotify", timeout=6.0)
    if spawned:
        app_registry.switch_to_window(spawned["title"])
        LOG.info(f"SPOTIFY_WINDOW: Launched new HWND={spawned['hwnd']} (aumid={spawned['aumid']})")
    return spawned, sp_aumid


def _ensure_active_device(timeout_sec: float = 10.0) -> str:
    """Return active Spotify device ID, or focus/launch Spotify PWA and poll /me/player/devices up to 10s."""
    r = _api("GET", "/me/player/devices")
    r.raise_for_status()
    devices = r.json().get("devices", [])
    active = next((d for d in devices if d.get("is_active") and d.get("id")), None)
    if active:
        return active["id"]
    if devices and devices[0].get("id"):
        did = devices[0]["id"]
        _api("PUT", "/me/player", json={"device_ids": [did], "play": False})
        return did

    # No device registered yet -> reuse or launch Spotify PWA dynamically via pwa_identity
    _focus_or_launch_spotify_pwa()

    def _poll_device():
        r_dev = _api("GET", "/me/player/devices")
        if r_dev.status_code == 200:
            devs = r_dev.json().get("devices", [])
            if devs and devs[0].get("id"):
                return devs[0]["id"]
        return None

    did = pwa_identity.wait_until(_poll_device, timeout=timeout_sec, interval=0.5)
    if did:
        _api("PUT", "/me/player", json={"device_ids": [did], "play": False})
        return did
    raise TimeoutError("Spotify web player device /me/player/devices par 10s mein register nahi hua.")


def _verify_spotify_smtc(expected_label: str, sp_aumid: str) -> tuple[bool, str, str]:
    """Verify via exact Spotify PWA AUMID first; fall back to parent-Brave fuzzy match and log path."""
    if sp_aumid:
        st = smtc.get_aumid_session_state(sp_aumid)
        if st.get("found") and st.get("is_playing"):
            LOG.info(f"SPOTIFY_SMTC_PATH: exact_pwa_aumid ({sp_aumid}) -> title={st['title']!r}")
            return True, "exact_pwa_aumid", f"{st['title']} ({st['artist']})".strip(" ()")
    ver = smtc.verify_brave_playback_title(expected_label, require_playing=True)
    if ver.get("verified"):
        LOG.info(f"SPOTIFY_SMTC_PATH: parent_brave_fuzzy_fallback -> title={ver['title']!r} (score={ver['score']})")
        return True, "parent_brave_fuzzy_fallback", f"{ver['title']} ({ver['artist']})".strip(" ()")
    return False, "none", ""


def _try_content_uri_play(query: str) -> Optional[str]:
    """Open the best search hit via a ``spotify:`` URI. Returns a message or None.

    Only used when the Web API cannot start playback (Free tier) or is not
    authenticated.  A URI launch is deterministic and needs no screen scraping,
    so it is tried before OCR.  It may still be refused by Spotify for Free
    accounts on some content, which is why the caller keeps the UI path.
    """
    q = _clean_hinglish_query(query)
    if not q or q.lower() in ("music", "song", "good music", "some good music", "something"):
        return None
    try:
        item, payload, label = _search_best_match(q)
    except Exception as exc:
        LOG.info(f"SPOTIFY_URI: search unavailable ({type(exc).__name__}: {exc})")
        return None

    uri = ""
    if isinstance(payload, dict):
        uris = payload.get("uris") or []
        if uris:
            uri = uris[0]
        elif payload.get("context_uri"):
            uri = payload["context_uri"]
    if not uri and isinstance(item, dict):
        uri = item.get("uri") or ""
    if not uri:
        LOG.info("SPOTIFY_URI: best match had no spotify: URI")
        return None

    try:
        os.startfile(uri)
    except Exception as exc:
        LOG.warning(f"SPOTIFY_URI: open failed for {uri} ({type(exc).__name__}: {exc})")
        return None

    sp_info = pwa_identity.discover_pwas().get("spotify")
    sp_aumid = sp_info["aumid"] if sp_info else ""
    ver = pwa_identity.wait_until(
        lambda: (lambda r: r if r[0] else None)(_verify_spotify_smtc(label, sp_aumid)),
        timeout=4.0,
        interval=0.3,
    )
    if ver:
        LOG.info(f"SPOTIFY_URI: playing via spotify: URI ({uri})")
        return f"Spotify URI se '{ver[2]}' play ho gaya ({ver[1]})."
    LOG.info(f"SPOTIFY_URI: launched {uri} but SMTC did not confirm playback")
    return f"Spotify URI se '{label}' khol diya (playback confirm nahi hua)."


def _fallback_ui_play(query: str, reason: str) -> str:
    """Extension DOM navigate/click first, then ``spotify:`` URI, else focus-guarded PWA UI."""
    from . import ext_bridge, screen_reader

    q = _clean_hinglish_query(query)
    if ext_bridge.is_connected() and q and q.lower() not in ("music", "song", "good music", "some good music"):
        _focus_or_launch_spotify_pwa()
        nav = ext_bridge.send_command(
            "navigate",
            {"site": "spotify", "url": f"https://open.spotify.com/search/{urllib.parse.quote(q)}"},
            timeout=5.0,
        )
        if nav.get("ok"):
            sp_info = pwa_identity.discover_pwas().get("spotify")
            sp_aumid = sp_info["aumid"] if sp_info else ""
            res_clk = pwa_identity.wait_until(
                lambda: (lambda r: r if r.get("ok") else None)(
                    ext_bridge.send_command("click_first_result", {"site": "spotify"})
                ),
                timeout=4.5,
                interval=0.4,
            )
            if res_clk:
                ver = pwa_identity.wait_until(
                    lambda: (lambda r: r if r[0] else None)(_verify_spotify_smtc(q, sp_aumid)),
                    timeout=3.5,
                    interval=0.3,
                )
                if ver:
                    return f"Spotify par '{ver[2]}' play ho gaya ({ver[1]})."
                return f"Spotify par '{q}' search karke play click kar diya."

    LOG.warning(f"FALLBACK_UI (Spotify): {reason}")

    # Phase 6: try a content URI before OCR.  Exact items (track/album/playlist
    # links) open directly in the Spotify app, which is far more reliable than
    # searching pixels, and it costs one API call.  Premium-only playback still
    # applies, so an authenticated-but-Free account may still need the UI path.
    uri_result = _try_content_uri_play(query)
    if uri_result:
        return f"{reason} {uri_result}"

    _, sp_aumid = _focus_or_launch_spotify_pwa()
    ok, fmsg = focus_guard.ensure_foreground_aumid(sp_aumid, pwa_key="spotify", timeout=2.0)
    if not ok:
        return f"{reason} {fmsg}"

    if q and q.lower() not in ("music", "song", "good music", "some good music"):
        def _find_search_box():
            if not pwa_identity.is_foreground_aumid(sp_aumid):
                return None
            for ln in screen_reader.find_ocr_lines_in_active_window():
                low = ln["text"].lower()
                if "what do you want to play" in low or low == "search":
                    return ln
            return None

        s_ln = pwa_identity.wait_until(_find_search_box, timeout=2.5, interval=0.3)
        if s_ln:
            ok_clk, fmsg = focus_guard.guarded_click(s_ln["x"], s_ln["y"], sp_aumid, pwa_key="spotify")
            if not ok_clk:
                return f"{reason} {fmsg}"
        else:
            ok_hk, fmsg = focus_guard.guarded_hotkey(("ctrl", "k"), sp_aumid, pwa_key="spotify")
            if not ok_hk:
                return f"{reason} {fmsg}"

        # Ctrl+K or clicking Search bar always focuses the Spotify search input -> clear old text cleanly
        ok_type, fmsg = focus_guard.guarded_type_and_submit(
            q, sp_aumid, pwa_key="spotify", clicked_input=True, press_enter=True
        )
        if not ok_type:
            return f"{reason} {fmsg}"

        def _find_songs_or_top():
            if not pwa_identity.is_foreground_aumid(sp_aumid):
                return None
            for ln in screen_reader.find_ocr_lines_in_active_window():
                low = ln["text"].lower().strip()
                if low == "songs" or low.startswith("songs") or "top result" in low:
                    return ln
            return None

        anchor = pwa_identity.wait_until(_find_songs_or_top, timeout=4.5, interval=0.35)
        if anchor and pwa_identity.is_foreground_aumid(sp_aumid):
            clicked_play = False
            try:
                import uiautomation as auto
                with auto.UIAutomationInitializerInThread():
                    fg = auto.GetForegroundControl()
                    doc = fg.DocumentControl(searchDepth=8)
                    root = doc if doc.Exists(0.4) else fg
                    for ctrl, _ in auto.WalkTree(root, maxDepth=22):
                        if getattr(ctrl, "ControlTypeName", "") == "ButtonControl":
                            bname = (getattr(ctrl, "Name", "") or "").lower().strip()
                            if (bname == "play" or bname.startswith("play ")) and "playlist" not in bname and "queue" not in bname:
                                r = ctrl.BoundingRectangle
                                if r and r.width() > 0:
                                    ok_p, _ = focus_guard.guarded_click(r.xcenter(), r.ycenter(), sp_aumid, pwa_key="spotify")
                                    if ok_p:
                                        clicked_play = True
                                        break
            except Exception as exc:
                # Was a bare `pass`: a UIA failure here silently fell through to a
                # blind double-click at an OCR-derived coordinate.
                LOG.info(f"SPOTIFY_UI: play-button UIA lookup failed ({type(exc).__name__}: {exc}); using anchor click")
            if not clicked_play:
                focus_guard.guarded_click(anchor["left"] + 120, anchor["bottom"] + 55, sp_aumid, pwa_key="spotify", double=True)
            ver = pwa_identity.wait_until(
                lambda: (lambda r: r if r[0] else None)(_verify_spotify_smtc(q, sp_aumid)),
                timeout=3.5,
                interval=0.3,
            )
            if ver:
                return f"{reason} Focus-guarded UI fallback se '{ver[2]}' play ho gaya ({ver[1]})."
    return f"{reason} Focus-guarded Spotify UI fallback chalaya ('{q or 'resume'}')."


def play_spotify(query: str = "") -> str:
    """Play music on Spotify via Web API (PKCE) + pwa_identity SMTC verification, with focus-guarded fallback."""
    sp_info = pwa_identity.discover_pwas().get("spotify")
    sp_aumid = sp_info["aumid"] if sp_info else ""
    try:
        product = get_account_product()
    except RuntimeError:
        return _fallback_ui_play(
            query,
            "Spotify Web API login nahi hai (docs/SPOTIFY_SETUP.md follow karo).",
        )
    except Exception as exc:
        return _fallback_ui_play(query, f"Spotify /me check fail hua ({exc}).")

    if product != "premium":
        msg = f"Tumhara Spotify account '{product}' (Free) hai — Spotify Web API Free tier par playback-start block karta hai."
        LOG.warning(msg)
        return _fallback_ui_play(query, msg)

    try:
        q = (query or "").strip()
        clean_q = _clean_hinglish_query(q)
        generic = not clean_q or clean_q.lower() in ("music", "song", "good music", "some good music", "something")
        did = _ensure_active_device(timeout_sec=10.0)

        if generic:
            r = _api("PUT", f"/me/player/play?device_id={did}", json={})
            r.raise_for_status()
            return "Spotify Premium par playback resume kar diya."

        _, payload, label = _search_best_match(q)
        r = _api("PUT", f"/me/player/play?device_id={did}", json=payload)
        if r.status_code == 403:
            LOG.warning("Spotify returned 403 on /me/player/play.")
            return _fallback_ui_play(q, "Spotify API ne 403 (Premium required) diya.")
        r.raise_for_status()

        verified = pwa_identity.wait_until(
            lambda: (lambda res: res if res[0] else None)(_verify_spotify_smtc(label, sp_aumid)),
            timeout=4.5,
            interval=0.3,
        )
        if verified:
            _, path_used, desc = verified
            return f"Spotify par '{desc}' play ho raha hai (SMTC {path_used})."
        return f"Spotify API se '{label}' play start kar diya hai."
    except Exception as exc:
        LOG.warning(f"Spotify API play error ({exc})")
        return _fallback_ui_play(query, f"Spotify API error ({exc}).")


def control_spotify(action: str, value: Optional[int] = None, query: str = "") -> str:
    """Control Spotify playback (pause, resume, next, previous, volume, seek, queue) via Web API, SMTC fallback."""
    act = action.lower().strip()
    try:
        product = get_account_product()
        if product != "premium":
            raise PermissionError(f"Spotify account is '{product}' (non-premium)")
        if act in ("pause", "stop"):
            _api("PUT", "/me/player/pause").raise_for_status()
            return "Spotify paused via API."
        if act in ("play", "resume"):
            _api("PUT", "/me/player/play", json={}).raise_for_status()
            return "Spotify resumed via API."
        if act == "next":
            _api("POST", "/me/player/next").raise_for_status()
            return "Spotify skipped to next track via API."
        if act in ("prev", "previous"):
            _api("POST", "/me/player/previous").raise_for_status()
            return "Spotify went to previous track via API."
        if act == "volume" and value is not None:
            vol = max(0, min(100, int(value)))
            _api("PUT", f"/me/player/volume?volume_percent={vol}").raise_for_status()
            return f"Spotify volume set to {vol}% via API."
        if act == "seek" and value is not None:
            pos_ms = max(0, int(value) * 1000)
            _api("PUT", f"/me/player/seek?position_ms={pos_ms}").raise_for_status()
            return f"Spotify seeked to {value}s via API."
        if act == "queue" and query:
            _, payload, label = _search_best_match(query)
            uri = (payload.get("uris") or [None])[0]
            if uri:
                _api("POST", f"/me/player/queue?uri={urllib.parse.quote(uri)}").raise_for_status()
                return f"Queued '{label}' on Spotify via API."
    except Exception as exc:
        LOG.warning(f"Spotify API control '{act}' failed ({exc}); falling back to SMTC.")

    if act in ("pause", "stop", "play", "resume", "next", "previous"):
        sp_info = pwa_identity.discover_pwas().get("spotify")
        if sp_info:
            st = smtc.get_aumid_session_state(sp_info["aumid"])
            if st.get("found"):
                res = smtc.control_aumid_smtc(sp_info["aumid"], act)
                return f"Spotify PWA SMTC ({act}): status={res['status']}, title={res['title']}"
        smtc_act = "play" if act == "resume" else ("pause" if act == "stop" else act)
        res = smtc.control_media_smtc(smtc_act)
        return f"SMTC fallback: {res}"
    return f"Spotify control '{act}' API aur SMTC dono par fail hua."


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Buggu Spotify Web API (PKCE) helper")
    ap.add_argument("--login", action="store_true", help="Run interactive PKCE OAuth login")
    ap.add_argument("--client-id", default="", help="Spotify Developer Client ID")
    ap.add_argument("--port", type=int, default=8888, help="Loopback callback port (127.0.0.1)")
    args = ap.parse_args()
    if args.login:
        cid = args.client_id or secrets_mgr.get_secret("SPOTIFY_CLIENT_ID")
        if not cid:
            raise SystemExit("Provide --client-id YOUR_SPOTIFY_CLIENT_ID")
        print(authenticate_interactive(cid, port=args.port))
    else:
        print("Spotify product:", get_account_product() if _get_valid_access_token() else "NOT_LOGGED_IN")
