"""Regression tests for the two YouTube playback bugs the user reported.

1. "baar baar nye tab khol rha hai" — every `play_youtube` spawned a new PWA
   window instead of using the open one.  Measured on this machine: one window
   open, ask for a second video -> 2 windows, a third -> 3.

2. "sahi gana nhi chala pa rha" — `ytsearch1:` returned the literal first hit, so
   the misspelled "keiserie" resolved to "ASMR OSAKA metro 400 Keiseries Live"
   and the wrong song played.

The tests below pin the decisions, not the desktop: which path is taken, and
whether a resolved title is accepted or rejected.  The live behaviour was
verified separately with real windows and SMTC.
"""

from __future__ import annotations

import types

import pytest

from buggu import browser_ctrl
from buggu import focus_guard as focus_guard_mod
from buggu import pwa_identity as pwa_identity_mod
from buggu import smtc as smtc_mod


@pytest.fixture()
def window_open(monkeypatch):
    """Pretend one YouTube PWA window is open, so the reuse path is reachable."""
    monkeypatch.setattr(
        pwa_identity_mod,
        "list_windows",
        lambda name=None: [
            {"hwnd": 4242, "aumid": "Brave._crx_youtube", "title": "YouTube", "pwa": "youtube"}
        ],
    )
    return 4242


@pytest.fixture()
def no_window(monkeypatch):
    monkeypatch.setattr(pwa_identity_mod, "list_windows", lambda name=None: [])


# --------------------------------------------------------------- window reuse


def test_open_window_is_reused_instead_of_spawning(monkeypatch, window_open) -> None:
    """The reported bug: a play command with YouTube open must not spawn a window."""
    spawned: list[str] = []
    searched: list[str] = []

    monkeypatch.setattr(
        browser_ctrl, "_resolve_youtube_video", lambda q: ("vid1", "Kesariya - Brahmastra", "Sony")
    )
    monkeypatch.setattr(
        browser_ctrl,
        "_youtube_search_in_window",
        lambda q, aumid, expected_title="": (searched.append(q), (True, "Kesariya - Brahmastra"))[1],
    )
    monkeypatch.setattr(
        browser_ctrl, "open_in_pwa", lambda p, u, backend="deeplink_spawn": spawned.append(u) or (1, [], "X")
    )

    out = browser_ctrl.play_youtube("kesariya")

    assert searched == ["kesariya"]
    assert spawned == [], "a window was spawned even though one was already open"
    assert "Kesariya" in out


def test_window_is_spawned_when_none_is_open(monkeypatch, no_window) -> None:
    spawned: list[str] = []

    monkeypatch.setattr(
        browser_ctrl, "_resolve_youtube_video", lambda q: ("vid1", "Kesariya - Brahmastra", "Sony")
    )
    monkeypatch.setattr(
        browser_ctrl, "open_in_pwa", lambda p, u, backend="deeplink_spawn": spawned.append(u) or (1, [], "X")
    )

    browser_ctrl.play_youtube("kesariya")

    assert len(spawned) == 1, "no window was open but no window was spawned"
    assert "watch?v=vid1" in spawned[0]


def test_failed_in_window_search_falls_back_to_spawning(monkeypatch, window_open) -> None:
    """Reuse is an optimisation; it must not turn a playable request into a failure."""
    spawned: list[str] = []

    monkeypatch.setattr(
        browser_ctrl, "_resolve_youtube_video", lambda q: ("vid1", "Kesariya - Brahmastra", "Sony")
    )
    monkeypatch.setattr(
        browser_ctrl, "_youtube_search_in_window", lambda q, aumid, expected_title="": (False, "window focus nahi mila")
    )
    monkeypatch.setattr(
        browser_ctrl, "open_in_pwa", lambda p, u, backend="deeplink_spawn": spawned.append(u) or (1, [], "X")
    )

    browser_ctrl.play_youtube("kesariya")

    assert len(spawned) == 1


def test_aumid_is_read_from_the_live_window_not_rediscovered(monkeypatch, window_open) -> None:
    """`discover_pwas()` measured 1.9 s cold; a live window already has the AUMID."""

    def boom(*_a, **_k):
        raise AssertionError("discover_pwas() must not run when a live window exists")

    monkeypatch.setattr(pwa_identity_mod, "discover_pwas", boom)
    monkeypatch.setattr(
        browser_ctrl, "_resolve_youtube_video", lambda q: ("vid1", "Kesariya - Brahmastra", "Sony")
    )
    seen: list[str] = []
    monkeypatch.setattr(
        browser_ctrl,
        "_youtube_search_in_window",
        lambda q, aumid, expected_title="": (seen.append(aumid), (True, "ok"))[1],
    )

    browser_ctrl.play_youtube("kesariya")
    assert seen == ["Brave._crx_youtube"]


# ---------------------------------------------------------- search-quality guard


@pytest.mark.parametrize(
    "query,title",
    [
        ("kesariya", "Kesariya - Brahmāstra | Ranbir Kapoor, Alia Bhatt | Pritam | Arijit Singh"),
        ("kesariya song", "Kesariya - Brahmāstra | Ranbir Kapoor, Alia Bhatt"),
        ("despacito", "Luis Fonsi - Despacito ft. Daddy Yankee"),
        ("tum hi ho", "Aashiqui 2: Tum Hi Ho 8K Full Song | Aditya Roy Kapur"),
        ("hanuman chalisa", "श्री हनुमान चालीसा | Shree Hanuman Chalisa Original"),
        ("shape of you", "Ed Sheeran - Shape of You (Official Music Video)"),
        ("lofi beats", "lofi hip hop radio - beats to relax/study to"),
        ("arijit singh", "Best Of Arijit Singh 2024 | Arijit Singh Hits Songs"),
    ],
)
def test_real_queries_match_their_titles(query: str, title: str) -> None:
    assert browser_ctrl._yt_match_score(query, title) >= browser_ctrl._YT_MATCH_MIN


@pytest.mark.parametrize(
    "query,title",
    [
        # The exact wrong-song case from the user's log.
        ("keiserie", "ASMR OSAKA metroⓂ️ 400 Keiseries Live"),
        ("eminem", "Kesariya - Brahmāstra | Ranbir Kapoor"),
        ("despacito", "Kesariya - Brahmāstra | Ranbir Kapoor"),
        ("hanuman chalisa", "Luis Fonsi - Despacito ft. Daddy Yankee"),
    ],
)
def test_wrong_titles_are_rejected(query: str, title: str) -> None:
    assert browser_ctrl._yt_match_score(query, title) < browser_ctrl._YT_MATCH_MIN


def test_fuzzy_ratio_would_have_accepted_the_wrong_song() -> None:
    """Documents *why* the guard is whole-word and not fuzzy.

    `partial_ratio` scores the misspelled query against the wrong title higher
    than or equal to a genuine match, so no fuzzy threshold can separate them.
    If someone "simplifies" the guard to a fuzzy ratio later, this test explains
    why that reintroduces the bug.
    """
    from rapidfuzz import fuzz

    wrong = fuzz.partial_ratio("keiserie", "ASMR OSAKA metroⓂ️ 400 Keiseries Live")
    right = fuzz.partial_ratio("kesariya", "Kesariya - Brahmāstra | Ranbir Kapoor")

    assert wrong >= right, f"fuzzy separation reappeared: wrong={wrong} right={right}"
    assert browser_ctrl._yt_match_score("keiserie", "ASMR OSAKA metroⓂ️ 400 Keiseries Live") == 0.0


def test_weak_match_reports_nahi_mila_instead_of_playing(monkeypatch, window_open) -> None:
    spawned: list[str] = []
    monkeypatch.setattr(
        browser_ctrl,
        "_resolve_youtube_video",
        lambda q: ("wrong", "ASMR OSAKA metroⓂ️ 400 Keiseries Live", "ASMR"),
    )
    monkeypatch.setattr(
        browser_ctrl, "open_in_pwa", lambda p, u, backend="deeplink_spawn": spawned.append(u) or (1, [], "X")
    )

    out = browser_ctrl.play_youtube("keiserie")

    assert "nahi mila" in out.lower()
    assert spawned == [], "the wrong song was played anyway"


def test_stopword_only_query_still_plays(monkeypatch, window_open) -> None:
    """A generic request like "music" has no identity word; rank is the only signal."""
    monkeypatch.setattr(
        browser_ctrl, "_resolve_youtube_video", lambda q: ("vid1", "Some Song", "Chan")
    )
    monkeypatch.setattr(
        browser_ctrl, "_youtube_search_in_window", lambda q, aumid, expected_title="": (True, "Some Song")
    )

    out = browser_ctrl.play_youtube("music")
    assert "Some Song" in out


# ------------------------------------------------------------ result selection


def _line(text: str, x: int, y: int) -> dict:
    return {"text": text, "x": x, "y": y, "left": x - 40, "top": y - 8}


def test_header_search_field_is_never_picked_as_a_result() -> None:
    """Measured bug: clicking the query echo opened nothing while the old song played.

    On the "tum hi ho" results page the header field OCRed as exactly "tum hi ho",
    which shares every word with the resolved title, so it scored a perfect match
    and was clicked.  It sits above the filter chips, and results never do.
    """
    lines = [
        _line("YouTube", 406, 240),
        _line("tum hi ho", 628, 237),  # header field — the false positive
        _line("+ Create", 1303, 239),
        _line("All", 384, 308),
        _line("Shorts", 460, 308),
        _line("Videos", 789, 308),
        _line("Tum Hi Ho (Lyrics)|Arijit Singh|Aashiqui", 1131, 360),
    ]

    picked = browser_ctrl._youtube_pick_result(lines, "Tum Hi Ho (Lyrics)|Arijit Singh|Aashiqui 2|@tseries")

    assert picked is not None
    assert picked["text"].startswith("Tum Hi Ho (Lyrics)"), f"picked {picked['text']!r}"
    assert picked["y"] > 308


def test_no_result_line_means_failure_not_a_blind_enter(monkeypatch) -> None:
    """A verified results page without a matching row must not be reported as success.

    Measured: the old code pressed Enter (which only focuses the search box) and
    returned True, so the reply named a song that was never opened.
    """
    monkeypatch.setattr(browser_ctrl, "_youtube_submit_search", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(browser_ctrl, "_youtube_ocr_lines", lambda: [_line("All", 384, 308)])
    monkeypatch.setattr(browser_ctrl, "_youtube_pick_result", lambda *a, **k: None)
    monkeypatch.setattr(
        focus_guard_mod, "ensure_foreground_aumid", lambda *a, **k: (True, "ok")
    )
    monkeypatch.setattr(
        pwa_identity_mod, "pick_target_window", lambda *a, **k: {"hwnd": 4242}
    )
    monkeypatch.setattr(pwa_identity_mod, "is_foreground_aumid", lambda *a, **k: True)

    played, detail = browser_ctrl._youtube_search_in_window(
        "tum hi ho", "Brave._crx_youtube", expected_title="Tum Hi Ho"
    )

    assert played is False
    # The generic "youtube window nahi mila" also contains "nahi mila", so assert
    # on the specific sentence that proves the search itself is what failed.
    assert detail == "search hui par matching video nahi mila"


def test_a_click_that_never_navigates_is_not_success(monkeypatch) -> None:
    """Measured false positive: reply named Tum Hi Ho while Despacito was audible.

    The click landed on a non-navigating line, yet a stale SMTC session was enough
    for the old code to return True.  Success now requires the click to navigate
    (a player timecode appears where a results page had none).
    """
    clicks: list[tuple[int, int]] = []
    monkeypatch.setattr(browser_ctrl, "_youtube_submit_search", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(browser_ctrl, "_youtube_ocr_lines", lambda: [_line("All", 384, 308)])
    monkeypatch.setattr(
        focus_guard_mod, "ensure_foreground_aumid", lambda *a, **k: (True, "ok")
    )
    monkeypatch.setattr(
        pwa_identity_mod, "pick_target_window", lambda *a, **k: {"hwnd": 4242}
    )
    monkeypatch.setattr(
        browser_ctrl,
        "_youtube_pick_result",
        lambda *a, **k: _line("Tum Hi Ho Full Song Aashiqui", 1131, 360),
    )
    monkeypatch.setattr(pwa_identity_mod, "is_foreground_aumid", lambda *a, **k: True)
    monkeypatch.setattr(pwa_identity_mod, "list_windows", lambda *a, **k: [])
    monkeypatch.setattr(
        focus_guard_mod,
        "guarded_click",
        lambda x, y, *a, **k: (clicks.append((x, y)), (True, "ok"))[1],
    )
    monkeypatch.setattr(browser_ctrl, "_youtube_timecode_present", lambda *a, **k: False)
    monkeypatch.setattr(
        smtc_mod,
        "get_aumid_session_state",
        lambda *a, **k: {"found": True, "is_playing": True, "title": "Luis Fonsi - Despacito"},
    )

    played, detail = browser_ctrl._youtube_search_in_window(
        "tum hi ho", "Brave._crx_youtube", expected_title="Tum Hi Ho"
    )

    assert played is False, "a click that did not navigate was reported as success"
    assert len(clicks) == 2, "the non-navigating click was not retried"


# ------------------------------------------------------- candidate selection


def test_resolver_picks_the_candidate_that_matches_the_query(monkeypatch) -> None:
    """`ytsearch1` returned unrelated videos for some real queries; best-of-N fixes it."""
    entries = [
        {"id": "wrong1", "title": "Totally Unrelated Video", "channel": "A"},
        {"id": "wrong2", "title": "Another Unrelated Thing", "channel": "B"},
        {"id": "right", "title": "Tum Hi Ho Full Video - Aashiqui 2", "channel": "T-Series"},
    ]

    class FakeYDL:
        def __init__(self, opts):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download=False):
            assert "ytsearch" in url
            return {"entries": entries}

    import yt_dlp

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYDL)
    monkeypatch.setattr(browser_ctrl, "YOUTUBE_API_KEY", "")
    from buggu import secrets_mgr

    monkeypatch.setattr(secrets_mgr, "get_secret", lambda *a, **k: "")
    browser_ctrl._YT_RESOLVE_CACHE.clear()

    vid, title, channel = browser_ctrl._resolve_youtube_video("tum hi ho")

    assert (vid, title, channel) == ("right", "Tum Hi Ho Full Video - Aashiqui 2", "T-Series")
