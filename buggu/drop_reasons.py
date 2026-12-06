"""Structured reason codes for dropped/blocked audio and discarded transcripts.

Every place that discards audio, blocks an upload, or throws away a provider
result records exactly one of these values.  The metrics layer counts by cause,
so prose reasons are never parsed.  Codes are appended, never renamed, because
they end up in ``logs/metrics_latest.json`` and in baseline tables.
"""

from enum import Enum


class DropReason(str, Enum):
    # Wake gate / privacy
    IDLE_NO_WAKE = "idle_no_wake"
    SLEEPING_NO_WAKE = "sleeping_no_wake"
    WAKE_GATE_UNAVAILABLE = "wake_gate_unavailable"
    WAKE_REQUIRED_BUT_MISSING = "wake_required_but_missing"
    SPEAKING = "speaking"
    MIC_GATED = "mic_gated"

    # Segmenter
    TOO_SHORT = "too_short"
    VAD_ERROR = "vad_error"
    EMPTY = "empty"
    NEAR_SILENT = "near_silent"

    # STT / gates
    EMPTY_TRANSCRIPT = "empty_transcript"
    HALLUCINATION = "hallucination"
    LOW_CONFIDENCE = "low_confidence"
    UNSUPPORTED_LANGUAGE = "unsupported_language"
    COHERENCE_BLEED = "coherence_bleed"
    SPEAKER_REJECTED = "speaker_rejected"
    CLOUD_BUDGET = "cloud_budget"

    # Provider health (counted as an error, not a deliberate drop)
    PROVIDER_ERROR = "provider_error"
    NO_PROVIDER = "no_provider"
