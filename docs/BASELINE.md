# Baseline — Phase 0 (media playing on speakers)

> **STATUS: PROVISIONAL — NOT A VALID WAKE-WORD BASELINE.**
> This run recorded **0 wake events**, so no "Hey Buggu" attempt could ever have
> reached the cloud. Two reasons:
> 1. There is no Picovoice AccessKey and no `data/models/hey_buggu_windows.ppn`,
>    so offline wake was unavailable (prerequisite **H1**).
> 2. The hotkey fallback was itself broken (three stacked bugs, see
>    `PHASE_0_REPORT.md` §5.10) — it registered the hotkey and then died before
>    the Windows message loop, and `WAKE_HOTKEY` events were never handled.
>
> The `idle_vad` row of 0.0 s is therefore **not** proof of a privacy win: no
> audio was uploaded because nothing ever woke the assistant, not because the
> wake gate correctly filtered it. The 80% command-success figure cannot be
> reconciled with 0 wake events and should be treated as unmeasured.
>
> Re-run this baseline after H1 (or with the fixed `Ctrl+Space` hotkey) and the
> real numbers will replace this section.

- Started: 2026-12-05T09:02:20
- Duration: 20 min (75 samples)
- Scenario: speech-heavy video playing on the laptop speakers throughout, with a few real "Hey Buggu" attempts and commands.
- Source of numbers: `logs/metrics_latest.json` (60 s exporter), last snapshot.

## The one number that matters

**Cloud audio while the video was playing: 0.0 s in 20 min ≈ 0 s/hour.**

Target after all phases: **0 s** in IDLE/SLEEPING. This run is the 'before' picture.

## Cloud audio by cause

| Cause | Seconds (1 h window, final) | Change during run |
|---|---|---|
| wake_triggered | 0.0 | +0.0 |
| followup | 0.0 | +0.0 |
| idle_vad | 0.0 | +0.0 |
| sleep_vad | 0.0 | +0.0 |
| other | 0.0 | +0.0 |

## Gates and drops

- Wake events: **0**
- Wake rejected by: {}
- Audio blocked locally (not uploaded): idle_no_wake=1108.8s, speaking=30.4s
- Transcripts dropped after STT: {}
- STT provider errors: {}
- Tool misses (action asked, prose answered): **0**

## Command success (typed in by you)

- Tried: 5, worked: 4 → **80.0%**

## Reference: the 2200 s/hour symptom

This run: **0 s/hour**. Your old logs showed ~2200 s/hour with media playing, which is the bug Phase 1/2 fix.

## What Phase 0 already proves

- Every second of cloud audio is now attributed to a cause (the table above).
- `idle_vad` / `sleep_vad` > 0 is exactly the leak Phase 1 must drive to zero.
- Metrics generated at: 2026-12-05T03:51:30+00:00 (snapshot age ? s)
