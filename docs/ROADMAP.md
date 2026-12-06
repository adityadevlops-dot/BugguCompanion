# Buggu phase roadmap (3–8)

**Provenance note.** There is no master-plan file in this repository. Phase 0, 1
and 2 exist as executed work with reports. Phases 3 and 5 are named by the
project's own gap list (`docs/ARCHITECTURE_CURRENT.md` §7) and Phase 7 is
referenced there as a privacy audit ("verified by grep in Phase 7"). Phases 4, 6
and 8 are **not** named anywhere in the repo; they are derived here from
`OPENCODE_HANDOFF.md` §4 (the handoff's own priority list) and from the gap list,
so that "all phases" has a concrete, checkable meaning.

This file is therefore a *reconstruction*, not a recovered plan. Each report
states its own scope in the same words used here.

| Phase | Theme | Source | Definition of done |
|---|---|---|---|
| 3 | Tool routing accuracy + YouTube latency | `ARCHITECTURE_CURRENT.md` §7 gaps 4, 5 | Router recall measured on a fixed utterance set; `play_youtube` returns without a ~7 s SMTC poll |
| 4 | STT reliability | `OPENCODE_HANDOFF.md` §4 Priority 3 | Deepgram `10053` tearing no longer forces a full fallback; hallucination filter unchanged in behaviour |
| 5 | Vision phone detection recall | §7 gap 6; handoff §4 Priority 1 | Detection recall measured; a second backend available; alerts do not cross-trigger |
| 6 | WhatsApp / Meet / Spotify hardening | handoff §4 Priority 4 | UIA matching and focus-guard behaviour covered by tests; no silent failure paths |
| 7 | Privacy + secrets audit | §6 "verified by grep in Phase 7" | Audio-egress, raw-audio-on-disk, secret-logging and PII-redaction invariants all verified by executable checks |
| 8 | Release hardening | derived | Full suite green, selftest green, no regression across phases 0–7, release checklist in one place |

Rules that apply to every phase (unchanged from earlier phases):

* One phase at a time, evidence pasted into `docs/PHASE_N_REPORT.md`.
* Never claim a fix without command output that shows it.
* Never save raw microphone audio; never log keys, tokens or phone numbers.
* No hardcoded paths, app IDs, model IDs — read from config/providers.
* Type hints, pytest coverage, structured logs, no silent `except`.
