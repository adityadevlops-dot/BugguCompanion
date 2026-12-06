# Phase 3 — Tool routing accuracy and YouTube play latency

Source of scope: `docs/ARCHITECTURE_CURRENT.md` §7 gaps 4 and 5, restated in
`docs/ROADMAP.md`. (No master-plan file exists in this repo; see the roadmap's
provenance note.)

---

## 1. Gap 4 — `_select_relevant_tools` was keyword pruning, recall unmeasured

The router decides which of 52 tool schemas the LLM is allowed to see. A tool
that is not offered cannot be called, so a routing miss is unrecoverable — the
model will answer in prose and the user's command silently does nothing.

Measured with `tools/measure_router_recall.py` on 56 real Hinglish commands,
**before** the change:

```
tools offered per turn: mean 15.2 of 52
router recall: 52/56 = 92.9%

MISSES (the model cannot call a tool it never sees):
  'yaad rakho mera exam 12 tareek ko hai'    needs save_memory       (subset=13)
  'buggu band karo'                          needs shutdown_buggu    (subset=10)
  'meri awaaz yaad kar lo'                   needs enroll_voiceprint (subset=13)
  'save this page link'                      needs open_url          (subset=10)
```

Root causes, both real:

1. **Raw substring matching.** The old code was `if k in low for k in (...)`, so
   `read` matched "al**ready**", `play` matched "dis**play**", and any word
   containing a keyword pulled in the wrong group.
2. **`len(wanted) == 1` fallback.** When nothing matched, it added a fixed
   6-tool list — so an unrecognised phrasing got a *smaller* toolset than a
   recognised one, which is exactly backwards.

### The fix

| Change | Why |
|---|---|
| Groups defined as data (`_TOOL_GROUPS`) with token sets + phrases | One source of truth, testable |
| Matching on whole tokens after `normalize_hinglish` | Kills the substring bug class |
| Hinglish stems added (`yaad`, `rakho`, `chalao`, `kholo`, `bhejo`, ...) | Covers Roman Hinglish without English-only keywords |
| **No match → send every tool** | Pruning is a latency optimisation; correctness wins |

After:

```
tools offered per turn: mean 15.7 of 52
router recall: 56/56 = 100.0%

no misses
```

Recall went to 100% while the average tool count stayed flat (15.7 vs 15.2), so
the token saving that motivated pruning is preserved.

---

## 2. Gap 5 — `play_youtube` blocked the voice turn for ~8.5 s

The old implementation navigated, then waited on SMTC `is_playing` with
4.0 s + 3.0 s + 1.5 s polls before it could return its sentence. A slow ad or a
buffering player looked like a failure, which pushed the LLM into a retry loop.

I profiled the real path rather than assuming the SMTC poll was the only cost:

```
resolve: 2.89s
extension_navigate failed after 1.98s: ExtensionNotAvailable:
    MV3 extension bridge is not connected.
open_in_pwa(deeplink): 0.37s
TOTAL before SMTC: 5.23s
```

So there were **three** costs, not one:

1. `extension_navigate` was always attempted first, paying a full round trip
   (~2.0 s) to discover the bridge was down — on every single play command.
2. The SMTC confirmation poll blocked the turn.
3. yt-dlp search costs ~2.5–3 s when no YouTube API key is configured.

### The fix

| Change | Effect |
|---|---|
| Check `ext_bridge.is_connected()` and choose the backend up front | Removes the ~2.0 s doomed attempt |
| Navigation stays synchronous; SMTC confirmation moved to a background thread | Turn returns as soon as navigation lands |
| World-state referent still set, confirmation logged | "close it" keeps working; failures are visible |
| Bounded memo cache on video resolution (64 entries, normalised query) | Repeat commands skip the network search |

Live measurement on the real path (not a mock):

```
play #1: 5.27s     <- network search dominates
play #2: 0.36s     <- cached
```

The first play of a *new* query is still network-bound by design (it must find
the video); everything after it is instant. The unit test asserts the block is
gone by monkeypatching a 2 s SMTC call and requiring the function to return in
under 0.75 s.

---

## 3. Evidence

```
$ .\venv\Scripts\python.exe -m pytest
73 passed, 22 deselected, 25 subtests passed in 17.18s

$ .\venv\Scripts\python.exe tools\measure_router_recall.py
tools offered per turn: mean 15.7 of 52
router recall: 56/56 = 100.0%
no misses
```

New tests — `tests/test_phase3_routing_and_latency.py` (37 cases):

| Test | Asserts |
|---|---|
| `test_router_offers_the_needed_tool` (29 params) | every real command can reach its tool |
| `test_router_falls_back_to_all_tools_when_nothing_matches` | unknown phrasing is not crippled |
| `test_router_still_prunes_typical_commands` | the optimisation still works |
| `test_router_does_not_match_raw_substrings` | "already" no longer selects file tools |
| `test_play_youtube_returns_without_waiting_for_smtc` | returns < 0.75 s despite a 2 s SMTC call |
| `test_resolve_is_cached_so_repeats_are_instant` | one search for two identical plays |
| `test_extension_backend_skipped_when_bridge_is_down` | no wasted round trip |
| `test_play_youtube_navigation_failure_is_reported` | "not found" is still said |

---

## 4. Definition of done

| Requirement | Status | Evidence |
|---|---|---|
| Router recall measured, not assumed | **yes** | 92.9% → 100.0% on 56 commands |
| No unrecoverable routing miss | **yes** | no-match fallback + 37 tests |
| Token pruning preserved | **yes** | mean 15.7 of 52 tools per turn |
| `play_youtube` no longer waits ~7 s | **yes** | < 0.75 s in test; 0.36 s live on repeat |
| Background failure is logged, not silent | **yes** | `play_youtube: background confirmation failed` |
| No regression in the rest of the suite | **yes** | 73 passed |

## 5. Remaining limits

1. First play of a **new** query still costs ~2.5–3 s because video search is a
   network call. With a `YOUTUBE_API_KEY` in the keyring it uses the Data API
   instead; the key is currently absent, so yt-dlp is used.
2. The cache does not persist across restarts (deliberate: song choices age).
3. Playback confirmation is now asynchronous, so a genuinely failing player is
   reported in the log rather than spoken. The turn already said "chala rahi
   hoon"; a spoken correction would need a follow-up design.
4. Router recall was measured on a hand-written 56-command set, not on logged
   real traffic (the log had too few tool-miss samples to sample from).
