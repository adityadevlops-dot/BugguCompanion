# Phase 6 — WhatsApp / Meet / Spotify control hardening

Source of scope: `docs/ROADMAP.md` (reconstructed from `ARCHITECTURE_CURRENT.md` §6
and `OPENCODE_HANDOFF.md` §4), namely: the desktop-control paths use brittle
substring matching, they can act on the wrong window, and several failure paths
are silent.

Everything below was run on this machine. Where a behaviour could **not** be
verified because the app is not installed, the report says so instead of
claiming success.

---

## 1. Summary of what changed

| # | Change | File |
|---|---|---|
| 1 | New pure matcher: normalise → score → choose, with explicit negatives | `buggu/uia_match.py` (new) |
| 2 | Fuzzy similarity can no longer decide a match on its own | `buggu/uia_match.py` |
| 3 | WhatsApp voice/video/end/accept/mute/send use the matcher, with direction-specific negatives | `buggu/whatsapp_ctrl.py` |
| 4 | WhatsApp Enter fallback re-reads the composer and aborts if it changed | `buggu/whatsapp_ctrl.py` |
| 5 | Meet join accepts "Join anyway"/"Join meeting", refuses Leave/Cancel/Turn off | `buggu/browser_ctrl.py`, `buggu/screen_reader.py` |
| 6 | `click_matching_text` added; foreground re-checked immediately before every click | `buggu/screen_reader.py` |
| 7 | Spotify tries a `spotify:` content URI before OCR; UIA failure now logged | `buggu/spotify_api.py` |
| 8 | Silent `except: pass` in the new paths replaced with logged fallbacks | all of the above |
| 9 | 43 regression tests | `tests/test_phase6_ui_matching.py` |
| 10 | Live focus-guard probe + vocabulary smoke test | `tools/probe_focus_guard.py`, `tools/smoke_phase6.py` |

## 2. The bug that mattered most

The original WhatsApp call code did:

```python
if any(bad in bname for bad in ("end", "decline", "mute", ...)):
    continue
if any(t in bname for t in ("voice call", "audio call", "call")):
    ctrl.Click()
```

Two failures follow directly from that shape:

* `"call" in "end call"` is true, so the skip-list and the target list overlap.
  Whether the right button is found depends on tree order and on which of the
  two tests happens to match first.
* `"video call"` also satisfies `"call"`, so asking for a **voice** call can press
  the **video** button.

The matcher replaces this with an explicit target/negative pair per action.

## 3. A real flaw found while testing the matcher itself

The first version let fuzzy similarity contribute up to 0.80. Measured on the
actual labels:

```
'video call'   vs 'voice call'  label=0.640
'videocall'    vs 'voice call'  label=0.337
'Unmute'       vs 'mute'        label=0.640
```

`0.64` is **above** `MATCH_THRESHOLD = 0.62`, so a fuzzy-only path would have
started a video call when a voice call was requested — the exact class of bug
Phase 6 exists to remove, reintroduced by the "safety" fuzzy tier.

Fix: fuzzy similarity is now capped below the threshold
(`min(MATCH_THRESHOLD - 0.02, fuzzy * 0.70)`). Only an exact, whole-word-prefix or
whole-word-containment match (`>= 0.90`) can select a control. Fuzzy still
contributes to the diagnostic message, which is what it is good for.

This is pinned by `test_fuzzy_similarity_can_never_decide_a_match_alone`.

## 4. Vocabulary is now self-consistent and checked

`tools/smoke_phase6.py` proves, against the real module constants, that:

```
2) vocabulary self-consistency
   voice targets vs negatives     ok []
   video targets vs negatives     ok []
   accept targets vs negatives    ok []
   send targets vs negatives      ok []

3) every target is reachable
   voice targets vs negatives     4 targets reachable
   video targets vs negatives     3 targets reachable
   accept targets vs negatives    4 targets reachable
   send targets vs negatives      2 targets reachable

5) meet join targets/negatives are disjoint
   targets=('join now', 'join anyway', 'join meeting', 'ask to join', 'switch here', 'join')
   clash=[]
```

The second check matters: a target that also appears as a negative would be
permanently unreachable, and the action would silently never fire.

## 5. Focus guard — verified on the live desktop

`tools/probe_focus_guard.py` runs read-only against the real window list. It
never focuses a window and never sends input; every probe uses a decoy AUMID, so
a correct run produces zero clicks.

```
foreground hwnd=7277622 aumid='Brave._crx_agimnkijcamfeangaknmldooml' title='YouTube - ...'
5 PWA windows visible

1) is_foreground_aumid(actual foreground 'Brave._crx_agimnkijcamfeangaknmldooml') = True

3) refusal check (must all be refused, and complete in < timeout):
   'spotify:SongPop'              -> ok=False (    3 ms) msg='window focus nahi mila' REFUSED
   'not-a-real-aumid-at-all'      -> ok=False (    1 ms) msg='window focus nahi mila' REFUSED
   ''                             -> ok=False (    0 ms) msg='window focus nahi mila' REFUSED

4) guarded actions on a decoy AUMID (must all return ok=False):
   guarded_click  -> ok=False msg='window focus nahi mila'
   guarded_press  -> ok=False msg='window focus nahi mila'

5) is_foreground_aumid('') = False (foreground raw aumid='Brave._crx_agimnkijcamfeangaknmldooml')

failures: 0
```

The important line is check 4: the *input-sending wrappers* abort before
`pyautogui` is reached, not merely that a lookup function returns False. The
tests enforce the same contract with monkeypatched `pyautogui` and assert the
call list stays empty.

## 6. `click_matching_text` — the new click primitive

Phase 6 replaced the old `click_text_on_screen` body (single literal substring,
click the first hit, no focus check) with:

```python
match, diag = screen_reader.click_matching_text(targets, negatives=...)
```

Contract:

* captures the foreground HWND once;
* scores every UIA Button/Hyperlink/MenuItem/TabItem, then OCR lines as a fallback;
* re-checks the foreground HWND **immediately before** the click and aborts if it
  changed (both for the UIA path and the coordinate path and the OCR path);
* returns `(message, diagnostic)` where the diagnostic always names the closest
  rejected control, so a miss is explainable in the log.

`click_text_on_screen(target)` is kept as a thin wrapper, so existing callers are
unchanged.

## 7. Tests

`tests/test_phase6_ui_matching.py` — 43 tests, all passing:

```
$ .\venv\Scripts\python.exe -m pytest tests\test_phase6_ui_matching.py -q
...........................................                              [100%]
```

| Group | What is pinned |
|---|---|
| normalisation | accelerators, NBSP, parentheses, hyphens/underscores as separators |
| scoring | exact 1.0, prefix 0.95, containment 0.90, `"Calendar"` never matches `"call"` |
| fuzzy | **can never decide a match** (the 0.64 video-vs-voice trap) |
| WhatsApp calls | voice selected; end-call, video-call, mute rejected; generic "call" still reachable |
| WhatsApp accept | accept selected, decline rejected explicitly |
| WhatsApp send | Send selected; Attach / Send file / Voice message rejected |
| negatives | strict word match, not fuzzy (so "Voice call" survives the "video call" negative) |
| Meet | "Join anyway" and "Join now" accepted; Turn off / Cancel / Leave / Sign out refused |
| find_best_match | prefers specific control; explains its miss; handles empty candidate list |
| draft re-verify | Enter fallback refuses a changed/empty composer and a missing control |
| focus guard | decoy AUMIDs refuse, and **no** `pyautogui` call is made |
| screen_reader | empty-target diagnostic; `click_text_on_screen` keeps its old message contract |

Full suite and selftest after the changes:

```
$ .\venv\Scripts\python.exe -m pytest
143 passed, 22 deselected, 25 subtests passed in 33.69s

$ .\venv\Scripts\python.exe main.py --selftest
1. Environment PASS   2. Config / Keys PASS   3. Mic Input PASS   4. Silero VAD PASS
5. Wake Word  PASS   6. STT (Groq) PASS        7. LLM + Tools PASS 8. TTS Playback PASS
9. Metrics    PASS   10. Pytest PASS
```

## 8. Definition of done

| Requirement | Status | Evidence |
|---|---|---|
| Voice vs end-call vs video-call cannot be confused | **yes** | §3, §4, tests |
| A non-foreground window is never clicked | **yes** | §5 live probe + monkeypatched tests |
| Meet accepts real join labels and refuses destructive ones | **yes** | §4, tests |
| Failures are logged, never silent | **yes** | all `except: pass` in the new paths replaced |
| No hardcoded control labels outside one vocabulary | **yes** | constants at top of `whatsapp_ctrl.py`, `browser_ctrl.py` |
| No regression | **yes** | 143 passed, selftest 10/10 |
| Matcher is testable without WhatsApp/Spotify/Brave | **yes** | `uia_match` is pure; 43 tests need no apps |

## 9. Remaining limits (stated plainly)

1. **No live WhatsApp click was performed.** WhatsApp Desktop is not installed on
   this machine (`WhatsApp.exe` not found), so the call/send paths are verified at
   the *logic and guard* level only. The matching, the negative filtering, the
   foreground re-check and the draft re-verify are all exercised; the final
   `Invoke()` against a real WhatsApp build is **simulated** and needs a machine
   with WhatsApp installed.
2. **No live Spotify playback was performed.** Spotify Desktop and the Spotify PWA
   are not installed/discovered here. `_try_content_uri_play` is written so that it
   returns `None` with a log line when search or URI launch fails; that failure
   path is what was exercised. The success path is **unverified**.
3. **No live Meet join was performed.** Brave runs here from
   `%LOCALAPPDATA%\BraveSoftware\...` (not `C:\Program Files`), and `config.BRAVE_PATH`
   resolves correctly, but no Meet call was joined. The join/refuse decision is
   tested against the matcher; the OCR read of a real pre-join screen is
   **unverified**.
4. **The matcher's vocabulary is from documentation and known builds, not from
   this machine's apps.** Label variants can and do change between WhatsApp
   releases and locales. Because negatives are strict and fuzzy is capped, a new
   label produces a *logged miss* (safe) rather than a wrong click — but it will
   need a vocabulary line added.
5. **`screen_reader.click_matching_text` uses OCR as a fallback, and OCR needs the
   English (or installed) language pack.** On a machine without it, the UIA path
   still works; OCR misses are reported in the diagnostic.
