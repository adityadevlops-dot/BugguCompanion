"""Phase 3: tool routing correctness and YouTube play latency.

Two measured claims:

1. ``_select_relevant_tools`` must never hide the tool a command needs. The old
   substring matcher scored 92.9% recall; a missing tool is unrecoverable
   because the model cannot call what it cannot see.
2. ``play_youtube`` must return without waiting for SMTC confirmation. The old
   path blocked for up to ~8.5 s (4.0 + 3.0 + 1.5 s polls).
"""

from __future__ import annotations

import time

import pytest

from buggu import browser_ctrl
from buggu import pwa_identity as pwa_identity_mod
from buggu.llm import ALL_TOOLS, _select_relevant_tools

# --------------------------------------------------------------------- routing
CASES = [
    ("open whatsapp", "open_application"),
    ("khyati ko message bhejo", "send_whatsapp_message"),
    ("whatsapp pe call lagao khyati ko", "call_whatsapp"),
    ("call cut kar do", "control_whatsapp_call"),
    ("play kesariya on youtube", "play_youtube"),
    ("gaana chala do", "play_youtube"),
    ("spotify pe lofi chalao", "play_spotify"),
    ("next song", "control_media"),
    ("youtube video 2x pe chalao", "youtube_video_control"),
    ("niche wala video", "pick_youtube_recommendation"),
    ("brave band karo", "close_application"),
    ("switch to chrome", "switch_window"),
    ("gmeet join karo", "open_google_meet"),
    ("google pe python decorators search karo", "search_google"),
    ("study plan banao aur notepad mein kholo", "save_and_open_note"),
    ("downloads folder kholo", "open_file_or_folder"),
    ("task add karo kal padhna hai", "add_task"),
    ("yaad rakho mera exam 12 tareek ko hai", "save_memory"),
    ("meri tasks dikhao", "list_tasks"),
    ("cpu kitna hai", "get_system_status"),
    ("camera on karo", "toggle_camera"),
    ("study mode start karo 45 minutes", "start_study_mode"),
    ("so ja", "sleep_buggu"),
    ("buggu band karo", "shutdown_buggu"),
    ("meri awaaz yaad kar lo", "enroll_voiceprint"),
    ("save this page link", "open_url"),
    # Phrasings that the old substring matcher got wrong.
    ("read file report.txt", "read_file"),
    ("already done kya", "list_tasks"),
    ("playlist band karo", "close_application"),
]


@pytest.mark.parametrize("text,needed", CASES)
def test_router_offers_the_needed_tool(text: str, needed: str) -> None:
    names = {t["function"]["name"] for t in _select_relevant_tools(text)}
    assert needed in names, f"{text!r} needs {needed}, got {sorted(names)}"


def test_router_falls_back_to_all_tools_when_nothing_matches() -> None:
    """Pruning is an optimisation; an unknown phrasing must not hide tools."""
    subset = _select_relevant_tools("zzz qqq vvv")
    assert len(subset) == len(ALL_TOOLS)


def test_router_still_prunes_typical_commands() -> None:
    """The fallback must not defeat the latency optimisation."""
    subset = _select_relevant_tools("play kesariya on youtube")
    assert len(subset) < len(ALL_TOOLS)


def test_router_does_not_match_raw_substrings() -> None:
    """'read' must not fire on 'already'; that was the old bug class."""
    from buggu.llm import _matched_groups

    assert "files" not in _matched_groups("already done kya")
    assert "files" in _matched_groups("read the file")


# ------------------------------------------------------------------- YouTube
def test_play_youtube_returns_without_waiting_for_smtc(monkeypatch) -> None:
    """Navigation is synchronous; confirmation must be pushed to the background."""
    calls: list[str] = []

    monkeypatch.setattr(
        browser_ctrl, "_resolve_youtube_video", lambda q: ("abc123", "Kesariya", "Arijit")
    )

    def fake_open(pwa, url, backend="deeplink_spawn"):
        calls.append(backend)
        return 111, [], "Brave.YouTube"

    monkeypatch.setattr(browser_ctrl, "open_in_pwa", fake_open)

    # No YouTube window here, so the spawn path is the one under test.  The test
    # must not look at the real desktop: an earlier version skipped this mock, so
    # it silently took the in-window search path whenever the owner happened to
    # have YouTube open, and then measured focus-guard timeouts as "latency".
    monkeypatch.setattr(pwa_identity_mod, "list_windows", lambda *_a, **_k: [])

    # If SMTC is consulted on the calling thread, this sleep would be felt.
    def slow_state(_aumid):
        time.sleep(2.0)
        return {"found": False}

    from buggu import smtc

    monkeypatch.setattr(smtc, "get_aumid_session_state", slow_state)

    start = time.perf_counter()
    out = browser_ctrl.play_youtube("Kesariya")
    elapsed = time.perf_counter() - start

    assert "Kesariya" in out
    # Backend is now chosen from the bridge state up front, instead of a doomed
    # extension attempt followed by a fallback.
    assert calls == ["deeplink_spawn"], calls
    assert elapsed < 0.75, f"play_youtube blocked for {elapsed:.2f}s waiting on SMTC"


def test_play_youtube_navigation_failure_is_reported(monkeypatch) -> None:
    monkeypatch.setattr(browser_ctrl, "_resolve_youtube_video", lambda q: ("", "", ""))
    out = browser_ctrl.play_youtube("nothing at all")
    assert "nahi mila" in out.lower() or "not found" in out.lower()


def test_open_web_app_youtube_with_query_uses_fast_path(monkeypatch) -> None:
    seen: list[str] = []

    def fake_play(q):
        seen.append(q)
        return "ok"

    monkeypatch.setattr(browser_ctrl, "play_youtube", fake_play)
    out = browser_ctrl.open_web_app("youtube", "lofi beats")
    assert seen == ["lofi beats"]
    assert out == "ok"


def test_resolve_is_cached_so_repeats_are_instant(monkeypatch) -> None:
    """Search is ~2.5-3 s over the network; a repeat must not pay it again."""
    from buggu import secrets_mgr

    calls: list[str] = []
    browser_ctrl._YT_RESOLVE_CACHE.clear()

    def fake_extract(self, url, download=False):
        calls.append(url)
        return {"entries": [{"id": "xyz", "title": "Song", "channel": "Chan"}]}

    import yt_dlp

    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", fake_extract)
    monkeypatch.setattr(secrets_mgr, "get_secret", lambda *a, **k: "")
    monkeypatch.setattr(browser_ctrl, "YOUTUBE_API_KEY", "")

    first = browser_ctrl._resolve_youtube_video("some song")
    second = browser_ctrl._resolve_youtube_video("  Some   SONG ")
    assert first == second == ("xyz", "Song", "Chan")
    assert len(calls) == 1, f"expected one search, got {len(calls)}"


def test_extension_backend_skipped_when_bridge_is_down(monkeypatch) -> None:
    """The old code always tried the extension first and ate a ~2 s failure."""
    attempted: list[str] = []

    # "T" shares no whole word with "x", so the new match guard would reject it
    # for a reason unrelated to what this test measures.  Use a title that
    # legitimately matches so the backend choice is the only variable.
    monkeypatch.setattr(
        browser_ctrl, "_resolve_youtube_video", lambda q: ("abc", "x song", "C")
    )
    # Isolate from the real desktop: an open YouTube window would take the
    # in-window path and never reach open_in_pwa.
    monkeypatch.setattr(pwa_identity_mod, "list_windows", lambda *_a, **_k: [])
    import types as _types

    monkeypatch.setattr(
        browser_ctrl,
        "ext_bridge",
        _types.SimpleNamespace(is_connected=lambda: False),
        raising=False,
    )

    def fake_open(pwa, url, backend="deeplink_spawn"):
        attempted.append(backend)
        return 1, [], "AUMID"

    monkeypatch.setattr(browser_ctrl, "open_in_pwa", fake_open)
    browser_ctrl.play_youtube("x")
    assert attempted == ["deeplink_spawn"], attempted
