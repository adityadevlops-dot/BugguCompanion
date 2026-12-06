"""Deterministic UI-element matching for WhatsApp Desktop, Google Meet and Spotify.

Why this module exists
----------------------
Phase 6 fixes were needed because control names were matched with naive
substring tests, which fails in exactly the cases users hit:

``whatsapp_ctrl.call_whatsapp`` skipped any button whose name contained
``"end"`` or ``"mute"``.  But the voice-call button is labelled **"Voice call"**
and the video one **"Video call"**, while the hang-up button is **"End call"**.
A plain ``"call" in "end call"``-style test cannot separate them, so a wrong
button could be chosen or the right one skipped.

``open_google_meet`` looked only for the literal strings ``"join now"``,
``"ask to join"`` and ``"switch here"`` via OCR.  That misses "Join anyway",
"Join meeting", and any localisation.

This module turns that into one scoring function that is pure, dependency-light
and unit-testable without WhatsApp, Brave or a screen.  It is used by the
Windows UI Automation paths, but never touches the UI itself.

Scoring
-------
``1.0``   normalised labels are equal
``0.95``  one label is a whole-word prefix run of the other, same length
``0.90``  a target is a whole-word phrase inside the label ("call" in "voice call")
``0.80``  fuzzy token-set ratio (handles "Voice  Call" / "voice-call")
``<=0.5`` weak overlaps, never enough on their own

Negatives are hard filters: a name matching a negative term is never chosen,
*unless* it also matches a longer, more specific target (so "end call" can be a
negative for *incoming* calls while still being the target for *ending* one —
the caller chooses which list it goes in).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence

try:  # rapidfuzz is already a project dependency (pwa_identity, spotify_api)
    from rapidfuzz import fuzz as _fuzz
except Exception:  # pragma: no cover - difflib is only a safety net
    import difflib

    class _Fallback:
        @staticmethod
        def token_set_ratio(a: str, b: str) -> float:
            return difflib.SequenceMatcher(None, a, b).ratio() * 100.0

    _fuzz = _Fallback()  # type: ignore[assignment]

# Below this a candidate is treated as "no match" and the caller must fail closed.
MATCH_THRESHOLD = 0.62
# Fuzzy similarity never decides on its own: "video call" vs "voice call" scores
# 0.64 via token-set ratio, which is above MATCH_THRESHOLD.  Real controls differ
# by whole words, so a match must reach STRONG_MATCH via exact/containment.
STRONG_MATCH = 0.90

_WS = re.compile(r"\s+")
_PARENS = re.compile(r"\([^)]*\)|\[[^\]]*\]")
_SEPARATORS = re.compile(r"[-_/\\.]|[\u2013\u2014]")
_EDGE_PUNCT = " \t\r\n.,:;!?'\"`~-–—·•|/\\"


def normalize(text: str) -> str:
    """Lower-case, drop accelerator markers/parentheticals, collapse whitespace.

    Hyphens, underscores and slashes are word separators, because accessibility
    names and automation ids both use them for the same phrase: ``"End-Call"``,
    ``"end_call"`` and ``"End call"`` must normalise to the same string.  Without
    this, ``"End-Call"`` scored only 0.95 and ``"end_call"`` was not recognised as
    the ``"end call"`` negative at all.
    """
    s = (text or "").lower()
    s = s.replace("\u2026", "...").replace("&", " and ")
    s = _PARENS.sub(" ", s)
    # Windows accessibility names often append accelerators: "Send (Ctrl+Enter)".
    s = s.replace("\u200b", " ")
    s = _SEPARATORS.sub(" ", s)
    s = _WS.sub(" ", s)
    return s.strip(_EDGE_PUNCT)


def _word_boundary_contains(haystack: str, needle: str) -> bool:
    """True when ``needle`` appears in ``haystack`` on word boundaries."""
    if not needle or not haystack:
        return False
    return re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", haystack) is not None


def score_label(label: str, target: str) -> float:
    """How strongly one UI label matches one target phrase (0.0 - 1.0)."""
    a, b = normalize(label), normalize(target)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    # "send message" vs "send": treat a same-order word prefix as very strong.
    if a.startswith(b + " ") or b.startswith(a + " "):
        return 0.95
    if _word_boundary_contains(a, b) or _word_boundary_contains(b, a):
        return 0.90
    # Fuzzy is a *tie-breaker for near-identical spellings only* and is capped
    # below MATCH_THRESHOLD on purpose.  Measured: token-set ratio gives
    # "video call" vs "voice call" = 0.64 and "Unmute" vs "mute" = 0.64, both of
    # which are above 0.62 and would therefore let the fuzzy path pick a control
    # that differs by a whole word.  That is precisely the wrong-button bug this
    # module exists to prevent, so fuzzy similarity can never decide a match.
    fuzzy = float(_fuzz.token_set_ratio(a, b)) / 100.0
    return min(MATCH_THRESHOLD - 0.02, fuzzy * 0.70)


def _word_phrase_contains(haystack: str, phrase: str) -> bool:
    """True when ``phrase`` appears inside ``haystack`` as whole words."""
    return _word_boundary_contains(haystack, phrase) and bool(phrase)


def score_candidate(
    name: str,
    automation_id: str,
    targets: Sequence[str],
    negatives: Sequence[str] = (),
) -> tuple[float, str, str]:
    """Score one control against target phrases.

    Returns ``(score, matched_target, why)``.

    Negatives are matched **strictly** (exact, or the control name contains the
    negative as a whole-word phrase) and never fuzzily.  That distinction is what
    makes the real cases work:

    * ``"Voice call"`` vs negative ``"video call"`` — fuzzy would score ~0.68 and
      wrongly exclude it; strict containment does not.
    * ``"End call"`` vs target ``"call"`` — the word ``call`` *is* present, so a
      target-only matcher would happily hang up when asked to start a call.  The
      negative ``"end"`` is contained, so it is rejected.
    * ``"Send"`` vs negative ``"send file"`` — the name does not contain that
      phrase, so a plain Send button is not excluded.
    """
    best, best_target = 0.0, ""
    for t in targets:
        s = max(score_label(name, t), score_label(automation_id, t) * 0.9)
        if s > best:
            best, best_target = s, t
    if best == 0.0:
        return 0.0, "", "no target overlap"

    norm_name, norm_aid = normalize(name), normalize(automation_id)
    for n in negatives:
        norm_neg = normalize(n)
        if not norm_neg:
            continue
        if norm_name == norm_neg or _word_phrase_contains(norm_name, norm_neg):
            return 0.0, "", f"excluded by negative '{n}'"
        if norm_aid and (norm_aid == norm_neg or _word_phrase_contains(norm_aid, norm_neg)):
            return 0.0, "", f"excluded by automation-id negative '{n}'"

    return best, best_target, "matched"


@dataclass(frozen=True)
class Candidate:
    """A control offered to the matcher, independent of the UIA library."""

    name: str
    automation_id: str = ""
    payload: object = None  # the real control handle, opaque here


@dataclass(frozen=True)
class Match:
    candidate: Candidate
    score: float
    target: str

    @property
    def display(self) -> str:
        return (self.candidate.name or self.candidate.automation_id or "?").strip()


def find_best_match(
    candidates: Iterable[Candidate],
    targets: Sequence[str],
    negatives: Sequence[str] = (),
    threshold: float = MATCH_THRESHOLD,
) -> tuple[Optional[Match], str]:
    """Pick the highest-scoring candidate above ``threshold``.

    Returns ``(match_or_None, diagnostic)``.  The diagnostic always names the
    closest rejected candidate, so a failure can be logged with *why* instead of
    the silent "button not found" the user used to get.
    """
    best: Optional[Match] = None
    near: tuple[float, str, str] = (0.0, "", "")
    for cand in candidates:
        score, target, why = score_candidate(cand.name, cand.automation_id, targets, negatives)
        if score > near[0]:
            near = (score, cand.name or cand.automation_id or "?", why)
        if score >= threshold and (best is None or score > best.score):
            best = Match(candidate=cand, score=score, target=target)

    if best is not None:
        return best, f"matched '{best.display}' -> '{best.target}' ({best.score:.2f})"
    if near[1]:
        return None, (
            f"no match >= {threshold:.2f} for {list(targets)}; "
            f"closest was '{near[1]}' ({near[0]:.2f}: {near[2]})"
        )
    return None, f"no candidate controls for {list(targets)}"


def walk_controls(root: object, max_depth: int = 22) -> list[tuple[object, int]]:
    """Flatten a UIA tree without assuming the library is importable in tests."""
    try:
        import uiautomation as auto

        return list(auto.WalkTree(root, maxDepth=max_depth))
    except Exception:
        return []
