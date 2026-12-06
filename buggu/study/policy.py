"""NudgePolicy: 5-tier nudging, anti-annoyance backoff & caps, away/drowsy rules, and threshold learning."""

from __future__ import annotations

import collections
from dataclasses import dataclass
from enum import Enum
from typing import Any

from .classify import LABEL_DISTRACTION, LABEL_PENDING

DWELL_SECONDS_BY_STRICTNESS: dict[str, float] = {
    "strict": 5.0,
    "normal": 15.0,
    "chill": 45.0,
}

# Pre-rendered Hinglish TTS line variants so Buggu never repeats the exact same sentence back-to-back
TTS_VARIANTS: dict[str, tuple[str, ...]] = {
    "DISTRACTION_2": (
        "Oye! {cause} mat chalao, abhi '{goal}' par focus karo!",
        "Focus break ho raha hai — {cause} band karo aur '{goal}' par dhyan do.",
        "Chalo wapas '{goal}' par aao, {cause} baad mein dekh lena!",
    ),
    "DISTRACTION_3": (
        "Kaafi der se {cause} chal raha hai. Break chahiye, ya '{goal}' par wapas chalein?",
        "{cause} par time jaa raha hai — 5 min ka break chahiye ya wapas '{goal}' shuru karein?",
    ),
    "PHONE_2": (
        "Phone side mein rakh do, abhi '{goal}' ka focus block chal raha hai.",
        "Oye! Phone rakh ke wapas '{goal}' par dhyan do!",
        "Phone abhi door rakho — '{goal}' complete karte hain.",
    ),
    "PHONE_3": (
        "Phone baar-baar haath mein aa raha hai. Break chahiye?",
        "Lagta hai focus toot raha hai — phone door rakhna hai ya break chahiye?",
    ),
    "DROWSY_1": (
        "Aankhein thak rahi hain — 2 minute ka paani break le lo ya face wash kar aao.",
        "Thoda neend aa rahi hai lagta hai! 2 minute uth ke paani pee lo.",
    ),
    "DROWSY_2": (
        "Dobara neend aa rahi hai — short break par chalein? Break chahiye?",
        "20 minute mein dusri baar drowsy detect hua. Ek short break le lein?",
    ),
    "DROWSY_3": (
        "Bahut neend aa rahi hai — ek lamba break le lo aur thoda rest kar lo.",
        "Aaj kaafi thakaan lag rahi hai — longer break lena better rahega!",
    ),
}


class ActionKind(str, Enum):
    NONE = "none"
    LOG_ONLY = "log_only"          # Tier 0
    SILENT_PULSE = "silent_pulse"  # Tier 1
    NUDGE = "nudge"                # Tier 2 / Tier 3
    PAUSE_TIMER = "pause_timer"    # Tier 4 (away > 2 min)
    ASK_ALLOW = "ask_allow"


@dataclass(frozen=True)
class Action:
    kind: ActionKind = ActionKind.NONE
    tier: int = 0
    message: str = ""
    severity: str = "info"
    enforce: str = ""
    signal_type: str = ""
    ask_break: bool = False


class NudgePolicy:
    """Anti-annoyance 5-tier NudgePolicy with exponential backoff, 3/10min cap, and threshold learning."""

    GLOBAL_CAP_COUNT = 3
    GLOBAL_CAP_WINDOW_S = 600.0  # 10 minutes
    CALIBRATION_GRACE_S = 10.0   # First 10 seconds of session

    def __init__(
        self,
        base_cooldown_s: float = 45.0,
        cooldown_s: float | None = None,
        strict_enforce_enabled: bool = False,
    ) -> None:
        self.base_cooldown_s = float(cooldown_s if cooldown_s is not None else base_cooldown_s)
        self.strict_enforce_enabled = bool(strict_enforce_enabled)

        self._voice_nudge_times: collections.deque[float] = collections.deque()
        self._last_signal_emit: dict[str, float] = {}
        self._signal_backoff_exp: dict[str, int] = {}
        self._signal_snoozed_until: dict[str, float] = {}
        self._global_snooze_until: float = -1e9
        self._drowsy_times: collections.deque[float] = collections.deque()
        self._variant_idx: dict[str, int] = {}

        # Learned per-signal thresholds (raised when user says "ye galat tha")
        self.thresholds: dict[str, float] = {
            "DISTRACTION_dwell_bonus_s": 0.0,
            "PHONE_dwell_bonus_s": 0.0,
            "DROWSY_cooldown_bonus_s": 0.0,
            "AWAY_silent_s": 30.0,
            "AWAY_pause_s": 120.0,
        }

    def dwell_for(self, strictness: str, signal_type: str = "DISTRACTION") -> float:
        base = DWELL_SECONDS_BY_STRICTNESS.get((strictness or "normal").lower(), 15.0)
        bonus = self.thresholds.get(f"{signal_type}_dwell_bonus_s", 0.0)
        return base + bonus

    def snooze_all(self, now_mono: float, minutes: float) -> None:
        self._global_snooze_until = max(self._global_snooze_until, now_mono + (minutes * 60.0))

    def snooze_signal(self, signal_type: str, now_mono: float, seconds: float = 300.0) -> None:
        sig = signal_type.upper()
        self._signal_snoozed_until[sig] = max(self._signal_snoozed_until.get(sig, -1e9), now_mono + seconds)

    def record_false_positive(self, signal_type: str, now_mono: float) -> dict[str, float]:
        sig = (signal_type or "DISTRACTION").upper()
        self.snooze_signal(sig, now_mono, seconds=300.0)
        if sig in ("DISTRACTION", "PHONE"):
            key = f"{sig}_dwell_bonus_s"
            self.thresholds[key] = self.thresholds.get(key, 0.0) + 10.0
        elif sig == "DROWSY":
            self.thresholds["DROWSY_cooldown_bonus_s"] = self.thresholds.get("DROWSY_cooldown_bonus_s", 0.0) + 30.0
        elif sig == "AWAY":
            self.thresholds["AWAY_pause_s"] = self.thresholds.get("AWAY_pause_s", 120.0) + 30.0
        return dict(self.thresholds)

    def _pick_variant(self, key: str, **fmt: Any) -> str:
        variants = TTS_VARIANTS.get(key, ("Focus wapas lao!",))
        idx = self._variant_idx.get(key, 0) % len(variants)
        self._variant_idx[key] = idx + 1
        return variants[idx].format(**fmt)

    def _can_voice_nudge(self, now_mono: float) -> bool:
        while self._voice_nudge_times and (now_mono - self._voice_nudge_times[0]) > self.GLOBAL_CAP_WINDOW_S:
            self._voice_nudge_times.popleft()
        return len(self._voice_nudge_times) < self.GLOBAL_CAP_COUNT

    def _signal_cooldown_for(self, sig: str) -> float:
        exp = min(4, self._signal_backoff_exp.get(sig, 0))
        extra = self.thresholds.get(f"{sig}_cooldown_bonus_s", 0.0)
        return (self.base_cooldown_s * (2 ** exp)) + extra

    def decide(self, signal: Any, context: dict[str, Any] | None = None) -> Action:
        ctx = context or {}
        now_mono = float(ctx.get("now_mono", 0.0))
        sig_type = str(ctx.get("signal_type") or "DISTRACTION").upper()
        state_val = str(ctx.get("study_state", "FOCUS")).upper()
        session_elapsed_s = float(ctx.get("session_elapsed_s", 999.0))
        idle_s = float(ctx.get("idle_s", 999.0))
        is_typing = bool(ctx.get("is_typing", False)) or (idle_s < 3.0)

        # Never nudge during breaks, meeting mode, active conversation, or first 2 min calibration
        if state_val in ("SHORT_BREAK", "LONG_BREAK", "PAUSED", "SETUP"):
            return Action(ActionKind.NONE, tier=0, signal_type=sig_type)
        if ctx.get("meeting_active") or ctx.get("user_speaking_or_mid_convo"):
            return Action(ActionKind.NONE, tier=0, signal_type=sig_type)
        if session_elapsed_s < self.CALIBRATION_GRACE_S and sig_type != "AWAY":
            return Action(ActionKind.LOG_ONLY, tier=0, signal_type=sig_type)

        # Snooze checks
        if now_mono < self._global_snooze_until:
            return Action(ActionKind.LOG_ONLY, tier=0, signal_type=sig_type)
        if now_mono < self._signal_snoozed_until.get(sig_type, -1e9):
            return Action(ActionKind.LOG_ONLY, tier=0, signal_type=sig_type)

        # Typing gate: never nudge within 3s of keyboard/mouse activity (unless fullscreen D3D)
        if is_typing and not ctx.get("fullscreen_d3d"):
            return Action(ActionKind.NONE, tier=0, signal_type=sig_type)

        # AWAY rules: <30s ignore; 30s-2m silent orb; >2m pause timer
        if sig_type == "AWAY":
            away_s = float(ctx.get("away_s", 0.0))
            if away_s < self.thresholds["AWAY_silent_s"]:
                return Action(ActionKind.NONE, tier=0, signal_type="AWAY")
            if away_s <= self.thresholds["AWAY_pause_s"]:
                return Action(ActionKind.SILENT_PULSE, tier=1, severity="info", signal_type="AWAY")
            return Action(ActionKind.PAUSE_TIMER, tier=4, severity="info", signal_type="AWAY")

        # LOOKING_DOWN / IDLE: log-only (Tier 0)
        if sig_type in ("LOOKING_DOWN", "IDLE"):
            return Action(ActionKind.LOG_ONLY, tier=0, severity="info", signal_type=sig_type)

        # DROWSY rules: 1st -> 2m break/water, 2nd in 20m -> short break, 3rd -> longer break
        if sig_type == "DROWSY":
            while self._drowsy_times and (now_mono - self._drowsy_times[0]) > 1200.0:
                self._drowsy_times.popleft()
            cd = self._signal_cooldown_for("DROWSY")
            if (now_mono - self._last_signal_emit.get("DROWSY", -1e9)) < cd:
                return Action(ActionKind.LOG_ONLY, tier=0, signal_type="DROWSY")
            if not self._can_voice_nudge(now_mono):
                return Action(ActionKind.SILENT_PULSE, tier=1, signal_type="DROWSY")
            self._drowsy_times.append(now_mono)
            count = len(self._drowsy_times)
            self._last_signal_emit["DROWSY"] = now_mono
            self._voice_nudge_times.append(now_mono)
            self._signal_backoff_exp["DROWSY"] = self._signal_backoff_exp.get("DROWSY", 0) + 1
            if count == 1:
                return Action(ActionKind.NUDGE, tier=2, message=self._pick_variant("DROWSY_1"), severity="nudge", signal_type="DROWSY")
            if count == 2:
                return Action(ActionKind.NUDGE, tier=3, message=self._pick_variant("DROWSY_2"), severity="nudge", signal_type="DROWSY", ask_break=True)
            return Action(ActionKind.NUDGE, tier=3, message=self._pick_variant("DROWSY_3"), severity="nudge", signal_type="DROWSY", ask_break=True)

        # DISTRACTION / PHONE
        label = str(ctx.get("label", ""))
        if sig_type == "DISTRACTION" and (label == LABEL_PENDING or label != LABEL_DISTRACTION):
            return Action(ActionKind.NONE, tier=0, signal_type=sig_type)

        strictness = str(ctx.get("strictness", "normal")).lower()
        dwell_required = self.dwell_for(strictness, sig_type)
        dwell_s = float(ctx.get("distracted_dwell_s", 0.0))
        if dwell_s < dwell_required:
            return Action(ActionKind.NONE, tier=0, signal_type=sig_type)

        cd = self._signal_cooldown_for(sig_type)
        last_t = self._last_signal_emit.get(sig_type, -1e9)
        if (now_mono - last_t) < cd:
            return Action(ActionKind.LOG_ONLY, tier=0, signal_type=sig_type)

        if not self._can_voice_nudge(now_mono):
            return Action(ActionKind.SILENT_PULSE, tier=1, severity="info", signal_type=sig_type)

        exp = self._signal_backoff_exp.get(sig_type, 0)
        tier = 3 if exp >= 1 else 2
        self._last_signal_emit[sig_type] = now_mono
        self._voice_nudge_times.append(now_mono)
        self._signal_backoff_exp[sig_type] = exp + 1

        cause = str(ctx.get("cause") or "distraction")
        goal = str(ctx.get("goal") or "padhai")
        vkey = f"{sig_type}_{tier}" if f"{sig_type}_{tier}" in TTS_VARIANTS else "DISTRACTION_2"
        msg = self._pick_variant(vkey, cause=cause, goal=goal)
        enforce = "pause_or_minimize" if (strictness == "strict" and self.strict_enforce_enabled) else ""
        return Action(
            kind=ActionKind.NUDGE,
            tier=tier,
            message=msg,
            severity="nudge",
            enforce=enforce,
            signal_type=sig_type,
            ask_break=(tier == 3),
        )
