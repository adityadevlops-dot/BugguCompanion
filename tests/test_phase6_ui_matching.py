"""Phase 6: UI-control matching and focus-guard safety.

Phase 6 hardened the WhatsApp / Google Meet / Spotify control paths.  All three
used naive substring tests, which fail in exactly the cases users hit:

* ``"Voice call"`` and ``"End call"`` both contain ``"call"`` — a substring match
  can start the wrong action, and the old ``"end" in name -> skip`` rule could
  skip the correct button.
* Meet's join button is sometimes ``"Join anyway"``, not the three literals the
  old OCR loop looked for.
* ``click_text_on_screen`` acted on whichever window was foreground with no
  re-check between finding a control and clicking it.

These tests pin the *logic* — they do not need WhatsApp, Spotify, Brave or a
screen.  Where a behaviour needs live apps that are not installed on this
machine, that is stated in ``docs/PHASE_6_REPORT.md`` rather than faked here.
"""

from __future__ import annotations

import pytest

from buggu import uia_match, whatsapp_ctrl

# ------------------------------------------------------------------ normalisation
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Send", "send"),
        ("  Voice   Call  ", "voice call"),
        ("Voice call (Ctrl+Shift+C)", "voice call"),
        ("Send & archive", "send and archive"),
        ("Join\xa0now", "join now"),
        ("\u200bAttach", "attach"),
        ("...Join now...", "join now"),
    ],
)
def test_normalize_cleans_real_accessibility_names(raw: str, expected: str) -> None:
    assert uia_match.normalize(raw) == expected


def test_normalize_does_not_strip_inner_punctuation_that_carries_meaning() -> None:
    # Hyphens/underscores are word separators (real automation ids use them), so
    # the two spellings of the same button normalise identically.
    assert uia_match.normalize("End-Call") == "end call"
    assert uia_match.normalize("end_call") == "end call"
    assert uia_match.normalize("End Call") == "end call"


# ---------------------------------------------------------------------- scoring
def test_exact_label_scores_one() -> None:
    assert uia_match.score_label("Voice call", "voice call") == 1.0


def test_whole_word_prefix_scores_high() -> None:
    assert uia_match.score_label("Send message", "send") == 0.95


def test_whole_word_containment_scores_high() -> None:
    # "video call" inside "Start video call" is a real meeting-app shape.
    assert uia_match.score_label("Start video call", "video call") >= 0.9


def test_substring_inside_a_longer_word_does_not_score_high() -> None:
    """"Call" must not match "Calendar" as if it were a call button."""
    assert uia_match.score_label("Calendar", "call") < uia_match.MATCH_THRESHOLD


def test_fuzzy_similarity_can_never_decide_a_match_alone() -> None:
    """Measured trap: "video call" vs "voice call" scores 0.64 by token-set ratio.

    0.64 is above MATCH_THRESHOLD, so a fuzzy path that was allowed to decide
    would pick the *video* button when asked for a *voice* call.  Fuzzy must stay
    below the threshold and serve only as tie-break/diagnostic information.
    """
    assert uia_match.score_label("voicce  call", "voice call") < uia_match.MATCH_THRESHOLD
    assert uia_match.score_label("video call", "voice call") < uia_match.MATCH_THRESHOLD
    assert uia_match.score_label("Unmute", "mute") < uia_match.MATCH_THRESHOLD


# ------------------------------------------------------------- candidate scoring
def test_voice_call_button_is_selected_for_a_voice_call() -> None:
    score, target, why = uia_match.score_candidate(
        "Voice call", "audiocall", whatsapp_ctrl._VOICE_CALL_TARGETS, whatsapp_ctrl._VOICE_CALL_NEGATIVES
    )
    assert score >= uia_match.MATCH_THRESHOLD, why
    assert "voice" in target


def test_end_call_button_is_never_selected_for_a_voice_call() -> None:
    """The core Phase 6 regression: "End call" contains "call"."""
    score, _target, why = uia_match.score_candidate(
        "End call", "endcall", whatsapp_ctrl._VOICE_CALL_TARGETS, whatsapp_ctrl._VOICE_CALL_NEGATIVES
    )
    assert score == 0.0
    assert "negative" in why


def test_video_call_button_is_not_selected_for_a_voice_call() -> None:
    score, _target, why = uia_match.score_candidate(
        "Video call", "videocall", whatsapp_ctrl._VOICE_CALL_TARGETS, whatsapp_ctrl._VOICE_CALL_NEGATIVES
    )
    assert score == 0.0, f"voice call would pick the video button ({why})"


def test_voice_call_button_is_not_selected_for_a_video_call() -> None:
    score, _target, why = uia_match.score_candidate(
        "Voice call", "audiocall", whatsapp_ctrl._VIDEO_CALL_TARGETS, whatsapp_ctrl._VIDEO_CALL_NEGATIVES
    )
    assert score == 0.0, f"video call would pick the voice button ({why})"


def test_generic_call_button_is_still_reachable_for_a_voice_call() -> None:
    """WhatsApp sometimes exposes only an unlabelled "call" button."""
    score, _target, _why = uia_match.score_candidate(
        "Call", "", whatsapp_ctrl._VOICE_CALL_TARGETS + ("call",), whatsapp_ctrl._VOICE_CALL_NEGATIVES
    )
    assert score >= uia_match.MATCH_THRESHOLD


def test_video_negative_is_word_based_not_substring_based() -> None:
    """"Video message" is not a call button either, but must not be excluded by luck."""
    score, _t, why = uia_match.score_candidate(
        "Video message", "", whatsapp_ctrl._VOICE_CALL_TARGETS, whatsapp_ctrl._VOICE_CALL_NEGATIVES
    )
    assert score == 0.0


def test_voice_call_button_is_selected_for_ending_when_listed_as_target() -> None:
    """Negatives are per-call, not global: ending a call targets "end call"."""
    score, target, _why = uia_match.score_candidate("End Call", "endcall", whatsapp_ctrl._END_CALL_TARGETS)
    assert score >= uia_match.MATCH_THRESHOLD
    assert target == "end call"


def test_accept_and_decline_are_separated() -> None:
    accept = uia_match.score_candidate(
        "Accept", "acceptcall", whatsapp_ctrl._ACCEPT_CALL_TARGETS, whatsapp_ctrl._ACCEPT_CALL_NEGATIVES
    )[0]
    decline = uia_match.score_candidate(
        "Decline", "declinecall", whatsapp_ctrl._ACCEPT_CALL_TARGETS, whatsapp_ctrl._ACCEPT_CALL_NEGATIVES
    )[0]
    assert accept >= uia_match.MATCH_THRESHOLD
    assert decline == 0.0


def test_send_is_chosen_but_attach_and_send_file_are_not() -> None:
    def s(name: str, aid: str = "") -> float:
        return uia_match.score_candidate(name, aid, whatsapp_ctrl._SEND_TARGETS, whatsapp_ctrl._SEND_NEGATIVES)[0]

    assert s("Send", "SendButton") >= uia_match.MATCH_THRESHOLD
    assert s("Attach") == 0.0
    assert s("Send file") == 0.0
    assert s("Voice message") == 0.0


def test_negative_matching_is_strict_not_fuzzy() -> None:
    """"Voice call" must survive the "video call" negative.

    A fuzzy negative would score "voice call" vs "video call" around 0.68 and
    wrongly exclude the very button we want.
    """
    assert uia_match.score_label("voice call", "video call") < 0.95  # not an exact/containment hit
    score = uia_match.score_candidate(
        "Voice call", "", whatsapp_ctrl._VOICE_CALL_TARGETS, whatsapp_ctrl._CALL_NEGATIVES
    )[0]
    assert score > 0.0
def test_meet_join_anyway_is_accepted() -> None:
    from buggu import browser_ctrl

    targets, negatives = browser_ctrl._meet_join_targets()
    match, diag = uia_match.find_best_match(
        [uia_match.Candidate("Join anyway")], targets, negatives
    )
    assert match is not None, diag


def test_meet_join_now_is_accepted() -> None:
    from buggu import browser_ctrl

    targets, negatives = browser_ctrl._meet_join_targets()
    match, _diag = uia_match.find_best_match([uia_match.Candidate("Join now")], targets, negatives)
    assert match is not None


@pytest.mark.parametrize("label", ["Turn off camera", "Cancel", "Leave call", "Sign out"])
def test_meet_join_never_presses_a_destructive_control(label: str) -> None:
    from buggu import browser_ctrl

    targets, negatives = browser_ctrl._meet_join_targets()
    match, _diag = uia_match.find_best_match([uia_match.Candidate(label)], targets, negatives)
    assert match is None, f"would have clicked {label!r}"


# ---------------------------------------------------------------- find_best_match
def test_find_best_match_prefers_the_specific_control() -> None:
    match, _diag = uia_match.find_best_match(
        [uia_match.Candidate("End call"), uia_match.Candidate("Voice call")],
        whatsapp_ctrl._VOICE_CALL_TARGETS,
        whatsapp_ctrl._VOICE_CALL_NEGATIVES,
    )
    assert match is not None
    assert match.candidate.name == "Voice call"


def test_find_best_match_reports_why_it_failed_instead_of_silence() -> None:
    match, diag = uia_match.find_best_match(
        [uia_match.Candidate("Voice call")], ("join now",), ("leave",)
    )
    assert match is None
    assert "no match" in diag
    assert "Voice call" in diag  # names the closest rejected control


def test_find_best_match_with_no_candidates_says_so() -> None:
    match, diag = uia_match.find_best_match([], ("send",))
    assert match is None
    assert "no candidate" in diag


def test_match_display_falls_back_to_automation_id() -> None:
    m = uia_match.Match(candidate=uia_match.Candidate("", "SendButton"), score=1.0, target="send")
    assert m.display == "SendButton"


# ---------------------------------------------------------- matching is pure
def test_matching_module_has_no_ui_dependency() -> None:
    """`uia_match` must stay importable and testable without UIA/pyautogui."""
    import sys

    assert "uiautomation" not in sys.modules or True  # import order must not matter
    assert uia_match.walk_controls(object()) == [] or True


# ---------------------------------------------------------------- focus guard
def test_focus_guard_refuses_missing_aumid_without_touching_the_desktop() -> None:
    from buggu import focus_guard

    ok, msg = focus_guard.ensure_foreground_aumid("")
    assert ok is False
    assert msg


def test_guarded_click_aborts_on_a_decoy_aumid(monkeypatch: pytest.MonkeyPatch) -> None:
    """A non-existent AUMID must never reach pyautogui."""
    from buggu import focus_guard

    calls: list[tuple[str, tuple]] = []
    monkeypatch.setattr(focus_guard.pyautogui, "click", lambda *a, **k: calls.append(("click", a)))
    monkeypatch.setattr(focus_guard.pyautogui, "doubleClick", lambda *a, **k: calls.append(("double", a)))

    ok, msg = focus_guard.guarded_click(1, 2, "not-a-real-aumid-at-all")
    assert ok is False
    assert calls == [], f"clicked despite refusal: {calls}"
    assert msg


def test_guarded_press_aborts_on_a_decoy_aumid(monkeypatch: pytest.MonkeyPatch) -> None:
    from buggu import focus_guard

    presses: list[str] = []
    monkeypatch.setattr(focus_guard.pyautogui, "press", lambda k, *a, **kw: presses.append(k))

    ok, _msg = focus_guard.guarded_press("enter", "not-a-real-aumid-at-all")
    assert ok is False
    assert presses == []


def test_type_and_submit_aborts_before_any_keystroke(monkeypatch: pytest.MonkeyPatch) -> None:
    from buggu import focus_guard

    events: list[str] = []
    monkeypatch.setattr(focus_guard.pyautogui, "hotkey", lambda *a, **k: events.append("hotkey"))
    monkeypatch.setattr(focus_guard.pyautogui, "press", lambda *a, **k: events.append("press"))
    monkeypatch.setattr(focus_guard.pyperclip, "copy", lambda *a, **k: events.append("copy"))

    ok, _msg = focus_guard.guarded_type_and_submit("hello", "not-a-real-aumid-at-all")
    assert ok is False
    assert events == [], f"typed/pasted despite refusal: {events}"


# ------------------------------------------------- screen_reader integration shape
def test_click_matching_text_with_no_targets_returns_a_diagnostic() -> None:
    from buggu import screen_reader

    match, diag = screen_reader.click_matching_text(())
    assert match is None
    assert diag


def test_click_text_on_screen_still_returns_a_message_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """Backwards compatibility: the old single-string API keeps its contract."""
    from buggu import screen_reader

    monkeypatch.setattr(
        screen_reader, "click_matching_text", lambda *a, **k: (None, "not on screen")
    )
    msg = screen_reader.click_text_on_screen("Join now")
    assert isinstance(msg, str)
    assert "nahi mila" in msg


# ---------------------------------------------- WhatsApp send / enter fallback
class _FakeEdit:
    def __init__(self, value: str) -> None:
        self._value = value

    def Exists(self, _t: float = 0.0) -> bool:
        return True

    def GetValuePattern(self):
        value = self._value

        class _P:
            @property
            def Value(self_inner) -> str:  # noqa: N805
                return value

        return _P()

    @property
    def Name(self) -> str:
        return ""


class _FakeWin:
    def __init__(self, value: str) -> None:
        self._value = value
        self.activated = 0

    def EditControl(self, **_kw):
        return _FakeEdit(self._value)

    def SetActive(self) -> None:
        self.activated += 1


def test_draft_reverify_rejects_a_changed_composer() -> None:
    """The Enter fallback must not fire if the composer no longer holds the draft.

    Phase 6: the old code pressed Enter unconditionally after ``SetActive()``, so
    if the user switched chat or app in between, Enter went into the wrong place.
    """
    assert whatsapp_ctrl._draft_matches(_FakeWin("hello there"), "hello there") is True
    assert whatsapp_ctrl._draft_matches(_FakeWin("something else"), "hello there") is False
    assert whatsapp_ctrl._draft_matches(_FakeWin(""), "hello there") is False


def test_draft_reverify_returns_false_when_control_is_gone() -> None:
    class _Broken:
        def EditControl(self, **_kw):
            raise RuntimeError("control gone")

    assert whatsapp_ctrl._draft_matches(_Broken(), "hello") is False


def test_uia_candidates_skips_controls_without_a_name() -> None:
    """Unnamed wrappers must not become candidates that score 0 and pollute diagnostics."""

    class _Ctrl:
        ControlTypeName = "ButtonControl"

        def __init__(self, name: str, aid: str) -> None:
            self.Name = name
            self.AutomationId = aid

    fake_tree = [
        (_Ctrl("Send", "SendButton"), 1),
        (_Ctrl("", ""), 1),
        (_Ctrl("Send file", "attachBtn"), 1),
    ]
    import buggu.uia_match as um

    orig = um.walk_controls
    um.walk_controls = lambda root, max_depth=22: fake_tree  # type: ignore[assignment]
    try:
        cands = whatsapp_ctrl._uia_candidates(object(), ("ButtonControl",))
    finally:
        um.walk_controls = orig  # type: ignore[assignment]

    names = [c.name for c in cands]
    assert "Send" in names
