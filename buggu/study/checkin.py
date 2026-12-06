"""Deterministic Hinglish slot-filling check-in dialog for Study Mode (no LLM on hot path)."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Optional

from ..nlu_normalize import normalize_hinglish, parse_duration_minutes, parse_yes_no

_KNOWN_APP_KEYWORDS: dict[str, tuple[str, str]] = {
    # keyword -> (rule_kind, rule_value)
    "colab": ("domain", "colab.research.google.com"),
    "google colab": ("domain", "colab.research.google.com"),
    "notion": ("domain", "notion.so"),
    "github": ("domain", "github.com"),
    "stackoverflow": ("domain", "stackoverflow.com"),
    "leetcode": ("domain", "leetcode.com"),
    "gfg": ("domain", "geeksforgeeks.org"),
    "geeksforgeeks": ("domain", "geeksforgeeks.org"),
    "youtube": ("domain", "youtube.com"),
    "yt": ("domain", "youtube.com"),
    "vscode": ("process", "code.exe"),
    "vs code": ("process", "code.exe"),
    "pycharm": ("process", "pycharm64.exe"),
    "obsidian": ("process", "obsidian.exe"),
    "anki": ("process", "anki.exe"),
    "pdf": ("process", "msedge.exe"),
    "chrome": ("process", "chrome.exe"),
    "brave": ("process", "brave.exe"),
}


@dataclass
class StudyConfig:
    goal: str = ""
    duration_min: int = 60
    pomodoro_focus_min: int = 50
    pomodoro_break_min: int = 10
    long_break_min: int = 20
    long_break_every: int = 4
    strictness: str = "normal"  # chill | normal | strict
    music_allowed: bool = False
    paper_study: bool = False
    allowed_items: list[str] = field(default_factory=list)
    allowed_rules: list[tuple[str, str]] = field(default_factory=list)  # (kind, value)
    phone_away_asked: bool = False
    phone_away_confirmed: Optional[bool] = None


def extract_allowed_rules(text: str) -> tuple[list[str], list[tuple[str, str]]]:
    """Extract allowed app/site names and rule tuples from Hinglish text."""
    norm = normalize_hinglish(text)
    items: list[str] = []
    rules: list[tuple[str, str]] = []
    for kw, (kind, val) in _KNOWN_APP_KEYWORDS.items():
        if re.search(rf"\b{re.escape(kw)}\b", norm):
            items.append(kw)
            if (kind, val) not in rules:
                rules.append((kind, val))
    # Also detect explicit domains like example.com
    for m in re.finditer(r"\b([a-z0-9-]+\.(?:com|org|in|io|dev|edu|net))\b", norm):
        dom = m.group(1)
        if ("domain", dom) not in rules:
            items.append(dom)
            rules.append(("domain", dom))
    return items, rules


def parse_one_sentence_start(utterance: str) -> StudyConfig:
    """Parse a one-sentence start like 'study mode 2 ghante DSA' with sensible defaults."""
    cfg = StudyConfig()
    norm = normalize_hinglish(utterance)

    dur = parse_duration_minutes(norm)
    if dur and dur > 0:
        cfg.duration_min = dur

    if "no break" in norm or "no breaks" in norm or "bina break" in norm:
        cfg.pomodoro_focus_min = cfg.duration_min
        cfg.pomodoro_break_min = 0
    else:
        pomo = re.search(r"\b(\d{1,3})\s*/\s*(\d{1,2})\b", norm)
        if pomo:
            cfg.pomodoro_focus_min = max(5, int(pomo.group(1)))
            cfg.pomodoro_break_min = max(0, int(pomo.group(2)))

    if "strict" in norm:
        cfg.strictness = "strict"
    elif "chill" in norm:
        cfg.strictness = "chill"
    elif "normal" in norm:
        cfg.strictness = "normal"

    if "music" in norm:
        yn = parse_yes_no(norm)
        cfg.music_allowed = True if yn is None else yn

    if any(w in norm for w in ("kitaab", "book", "notebook", "copy", "paper", "notes")):
        cfg.paper_study = True

    items, rules = extract_allowed_rules(norm)
    cfg.allowed_items = items
    cfg.allowed_rules = rules

    # Extract goal by stripping trigger/duration/modifier phrases
    goal_text = norm
    for pat in (
        r"\b(?:start\s+)?study\s+mode(?:\s+on)?\b",
        r"\b(?:main\s+)?task\s+karne\s+ja\s+raha\s+hoon\b",
        r"\bpadhne\s+ja\s+raha\s+hoon\b",
        r"\bpadhai\s+karne\s+ja\s+raha\s+hoon\b",
        r"\b\d+(?:\.\d+)?\s*(?:ghante|ghanta|hours?|hrs?|hr|h|minutes?|mins?|min|m)\b",
        r"\b(?:ek|do|teen|chaar|paanch|aadha|dedh)\s*(?:ghante|ghanta|minute)\b",
        r"\b(?:strict|chill|normal|no\s+breaks?|bina\s+break)\b",
        r"\b(?:ke\s+liye|karna\s+hai|padhna\s+hai|start\s+karo|lagao)\b",
    ):
        goal_text = re.sub(pat, " ", goal_text)
    goal_text = re.sub(r"\s+", " ", goal_text).strip()
    if goal_text and len(goal_text) >= 2:
        cfg.goal = goal_text
    return cfg


class CheckInDialog:
    """Deterministic multi-turn slot-filling dialog during StudyState.SETUP."""

    _SLOT_ORDER = (
        "goal",
        "duration_min",
        "pomodoro",
        "strictness",
        "music_allowed",
        "paper_study",
        "allowed_items",
        "phone_away",
    )

    def __init__(self, initial_cfg: StudyConfig | None = None, quick_mode: bool = False) -> None:
        self.cfg = initial_cfg or StudyConfig()
        self.filled: set[str] = set()
        if self.cfg.goal:
            self.filled.add("goal")
        if quick_mode:
            # In one-sentence start, pre-mark optional slots with defaults; still ask phone_away once
            self.filled.update({"duration_min", "pomodoro", "strictness", "music_allowed", "paper_study", "allowed_items"})
        self.current_slot: Optional[str] = self._next_missing_slot()

    def _next_missing_slot(self) -> Optional[str]:
        for slot in self._SLOT_ORDER:
            if slot not in self.filled:
                return slot
        return None

    def is_complete(self) -> bool:
        return self._next_missing_slot() is None

    def next_prompt(self) -> str:
        slot = self._next_missing_slot()
        self.current_slot = slot
        prompts = {
            "goal": "Aaj kya task ya topic padhna hai?",
            "duration_min": "Kitni der ka study session rakhna hai — jaise 1 ghanta ya 2 ghante?",
            "pomodoro": "Break pattern kya rakhein? Default 50/10 hai, ya 'no breaks' bol sakte ho.",
            "strictness": "Strictness level kya rakhein — chill, normal, ya strict?",
            "music_allowed": "Padhte waqt music allowed hai? Haan ya nahi?",
            "paper_study": "Kya kitaab ya notebook se paper study bhi karoge? Haan ya nahi?",
            "allowed_items": "Kaunse apps ya sites allowed hain — jaise Colab, Notion, DSA lecture?",
            "phone_away": "Phone door rakha hai?",
        }
        return prompts.get(slot or "", "Sab set hai! Study shuru karte hain.")

    def consume(self, utterance: str) -> tuple[bool, str]:
        """Process one user answer deterministically. Returns (is_complete, reply_text)."""
        norm = normalize_hinglish(utterance)
        slot = self.current_slot or self._next_missing_slot()

        if "default" in norm or "skip" in norm or "theek hai" == norm:
            if slot:
                self.filled.add(slot)
        elif slot == "goal":
            if norm:
                self.cfg.goal = norm
                self.filled.add("goal")
                # Also extract duration if user gave both
                dur = parse_duration_minutes(norm)
                if dur and dur > 0:
                    self.cfg.duration_min = dur
                    self.filled.add("duration_min")
        elif slot == "duration_min":
            dur = parse_duration_minutes(norm)
            if dur and dur > 0:
                self.cfg.duration_min = dur
                self.filled.add("duration_min")
            else:
                return False, "Samjhi nahi, kitne minute ya ghante ka timer lagana hai?"
        elif slot == "pomodoro":
            if "no break" in norm or "no breaks" in norm or "nahi" in norm or "bina break" in norm:
                self.cfg.pomodoro_focus_min = self.cfg.duration_min
                self.cfg.pomodoro_break_min = 0
                self.filled.add("pomodoro")
            else:
                m = re.search(r"\b(\d{1,3})\s*/\s*(\d{1,2})\b", norm)
                if m:
                    self.cfg.pomodoro_focus_min = max(5, int(m.group(1)))
                    self.cfg.pomodoro_break_min = max(0, int(m.group(2)))
                self.filled.add("pomodoro")
        elif slot == "strictness":
            if "strict" in norm:
                self.cfg.strictness = "strict"
            elif "chill" in norm:
                self.cfg.strictness = "chill"
            else:
                self.cfg.strictness = "normal"
            self.filled.add("strictness")
        elif slot == "music_allowed":
            yn = parse_yes_no(norm)
            if yn is None:
                return False, "Music allow karna hai ya nahi? Haan ya nahi bolo."
            self.cfg.music_allowed = yn
            self.filled.add("music_allowed")
        elif slot == "paper_study":
            yn = parse_yes_no(norm)
            if yn is None:
                return False, "Kitaab ya notebook use karoge? Haan ya nahi bolo."
            self.cfg.paper_study = yn
            self.filled.add("paper_study")
        elif slot == "allowed_items":
            items, rules = extract_allowed_rules(norm)
            if items:
                self.cfg.allowed_items = items
                self.cfg.allowed_rules = rules
            elif norm not in ("kuch nahi", "none", "nothing", "nahi"):
                self.cfg.allowed_items = [norm]
            self.filled.add("allowed_items")
        elif slot == "phone_away":
            self.cfg.phone_away_asked = True
            yn = parse_yes_no(norm)
            self.cfg.phone_away_confirmed = True if yn is None else yn
            self.filled.add("phone_away")

        if self.is_complete():
            return True, (
                f"Perfect! '{self.cfg.goal}' ke liye {self.cfg.duration_min} minute ka "
                f"{self.cfg.strictness} study session shuru ho raha hai. Focus karo!"
            )
        return False, self.next_prompt()
