# Phase 8 — Release hardening and cross-phase verification

Source of scope: `docs/ROADMAP.md` (reconstructed from `ARCHITECTURE_CURRENT.md`
and `OPENCODE_HANDOFF.md`). Phase 8 is the release gate: it does not add features,
it removes the remaining classes of silent failure and proves that phases 3–7
still hold together.

Every number below came from a command run on this machine.

---

## 1. Summary

| # | What Phase 8 did | File |
|---|---|---|
| 1 | Wrote an AST undefined-name checker (no linter is installed in the venv) | `tools/check_undefined_names.py` |
| 2 | It found a **second live `NameError`**: `asyncio` used but never imported | `buggu/stt.py` |
| 3 | Removed a UTF-8 BOM that a `Set-Content` rewrite added to `stt.py` (BOM breaks `ast.parse`) | `buggu/stt.py` |
| 4 | 24 release checks: no hardcoded paths/keys/model ids, risk-tier coverage, import hygiene, cross-phase invariants, BOM guard | `tests/test_phase8_release_checks.py` |
| 5 | Fixed the one live test whose premise Phase 7 deliberately removed | `tests/test_memory_and_security.py` |

No feature work, no changes to the audio/vision/control behaviour.

## 2. The undefined-name checker, and why it exists

The Phase 7 bug was `screen_reader` calling `_get_active_window_rect()`, which
never existed; a surrounding `except` converted the `NameError` into `[]`, so the
entire WinRT OCR tier was dead and the only trace was one warning line.

`ruff`, `flake8` and `pyflakes` are not installed in this venv, and adding a
dependency to a release phase is the wrong trade. Instead
`tools/check_undefined_names.py` is a focused AST pass:

* reports a name only when it is *loaded* inside a function,
* and is not a local, parameter, comprehension variable, `global`, import, module
  global, or builtin,
* and tolerates anything assigned anywhere in the file (so `getattr`-style dynamic
  code does not produce noise).

It parsed all 57 package files.

## 3. What it found, immediately

On the first run it hit a syntax error before it could check anything:

```
=== Phase 8 undefined-name check: 57 files ===

buggu\stt.py
  L1     in <module>(): SYNTAX_ERROR: invalid non-printable character U+FEFF

undefined-name findings: 1
```

That was my own damage: an earlier `Set-Content -Encoding utf8` rewrite of
`stt.py` had prepended a UTF-8 BOM. Python tolerates a BOM when executing a file
but `ast.parse` on the decoded text does not, so the checker correctly refused.
Removed it:

```
BOM removed; new size 21741
compile ok
```

`test_no_utf8_bom_in_package` now fails the release if any package file starts
with `EF BB BF` again.

With the parse fixed, the checker found a genuine runtime bug:

```
buggu\stt.py
  L165   in transcribe_stream_chunks(): asyncio

undefined-name findings: 1
```

`DeepgramStreamSession.transcribe_stream_chunks` did
`await asyncio.gather(_sender(), _receiver())` with no `import asyncio` in the
module. That method would have raised `NameError` on its first await — it could
never have completed once. It is not on the live path (Phase 4 chose HTTP/2 REST
over the WebSocket), which is exactly why it survived: unreachable code is not
dead code, it is untested code.

Fixed, then verified against a dead endpoint so the failure mode is observable:

```
clean failure: ConnectionRefusedError [WinError 1225] The remote computer refused the network conn
```

A clean network error instead of `NameError`. Final state:

```
=== Phase 8 undefined-name check: 57 files ===
undefined-name findings: 0
```

## 4. Release checks

`tests/test_phase8_release_checks.py` — 24 tests. These are structural, because a
release regression is cheap to catch statically.

| Group | What it pins |
|---|---|
| paths | no `C:\Users\<name>\...` absolute developer path in the package |
| keys | no literal `gsk_`/`AIza`/`sk-`/bot-token material in the package |
| model ids | model names come from `providers.yaml`; the single documented `nova-3` default must appear in the websocket URL the session builds |
| risk tiers | every one of the 51 schema tools has a tier, and all tiers are from the real vocabulary |
| risk semantics | `delete_file`, `send_whatsapp_message`, `call_whatsapp` are `outbound_destructive`; `get_system_status`, `list_tasks`, `read_file`, `find_files` are `read_only` |
| import hygiene | 8 pure modules import; importing `buggu` opens no `sounddevice`/`pyaudio` device |
| cross-phase | phase 6 targets/negatives stay disjoint; fuzzy can never decide a match; phase 5 thresholds are the swept values; phase 4 retry stays narrow |
| static | no undefined names, every file parses, no BOM, reports 3–7 exist and are non-trivial |

The risk-tier check found the project's real vocabulary rather than a guessed one:

```
tiers: {'read_only': 9, 'reversible': 39, 'outbound_destructive': 3}
tools with tier: 51
schema tools: 51
destructive: ['delete_file', 'send_whatsapp_message', 'call_whatsapp']
```

51 of 51 schema tools covered, and only three outbound-destructive ones — a
plausible number, not a placeholder set.

## 5. The one test Phase 7 invalidated

`tests/test_memory_and_security.py` is a live suite that asserted keys were *in
`.env`* so it could migrate them:

```
KEYRING_MIGRATED: []
AssertionError: assert ('GROQ_API_KEY' in [])
```

That premise is gone by design — Phase 7 blanked `.env` because the keys were
already in Credential Manager. The honest invariant is "every key resolves", not
"the migration copied it":

```python
for name in ("GROQ_API_KEY", "DEEPGRAM_API_KEY"):
    assert secrets_mgr.get_secret(name), f"{name} not resolvable from Credential Manager"
```

Re-run:

```
2 passed, 207 deselected in 18.10s
```

## 6. Final verification — all four gates

```
$ .\venv\Scripts\python.exe -m pytest
207 passed, 22 deselected, 25 subtests passed in 35.56s

$ .\venv\Scripts\python.exe main.py --selftest
1. Environment     PASS   Python 3.13.12, all 11 pkgs OK
2. Config / Keys   PASS   GROQ+Silero OK; Warn: PICOVOICE_ACCESS_KEY missing
3. Mic Input       PASS
4. Silero VAD      PASS   max_prob=1.000
5. Wake Word       PASS   Porcupine=OFFLINE(hotkey fallback), strip regex=True
6. STT (Groq)      PASS   2.14s -> 'Hi Buggu, what is the time?'
7. LLM + Tools     PASS   3.53s -> 'CPU 61.1 %, RAM 94.2 %, Battery 80 % (charging)...'
8. TTS Playback    PASS   played 2.21s via sounddevice
9. Metrics         PASS   causes=['idle_vad', 'wake_triggered'] snapshot_written=True
10. Pytest         PASS   (all collected tests)

$ .\venv\Scripts\python.exe tools\check_undefined_names.py
undefined-name findings: 0

$ .\venv\Scripts\python.exe tools\audit_secret_egress.py
plaintext secret hits: 0
contacts DB: 19 tables, enc: values=512, plaintext long-digit values=0
failures: 0
```

Live suites, with the three that need unavailable hardware/voices excluded:

```
$ .\venv\Scripts\python.exe -m pytest -m live \
    --ignore=tests/test_phase2_speaker.py \
    --ignore=tests/test_phase2_quality_gate.py \
    --ignore=tests/test_aec_protocol.py
2 passed, 207 deselected in 18.10s
```

## 7. Test inventory

Counted by a real `pytest --collect-only`, not a grep:

| Phase | Module | Tests |
|---|---|---|
| 3 | `test_phase3_routing_and_latency.py` | 37 |
| 4 | `test_phase4_stt_reliability.py` | 11 |
| 5 | `test_phase5_phone_detection.py` | 16 |
| 6 | `test_phase6_ui_matching.py` | 43 |
| 7 | `test_phase7_privacy_audit.py` | 40 |
| 8 | `test_phase8_release_checks.py` | 24 |
| | **total phase 3–8** | **171** |

Full suite is 207 tests in 20 files; the remainder are the phase 0–2 suites and
the live/cloud suites that are deselected by default.

## 8. Cross-phase definition of done

| Requirement (across phases 3–8) | Status | Evidence |
|---|---|---|
| Router never misses a tool it should offer | **yes** | Phase 3 report: 92.9% → 100% (56/56); pruning never removes on no-match |
| STT survives a transient socket death without a wasted turn | **yes** | Phase 4 report: `retry_repaired={'deepgram': 1.0}`, breaker `CLOSED` |
| Hallucinated decoder loops never reach the LLM | **yes** | Phase 4: structural repetition check; Phase 8 asserts it is wired |
| Phone detection recall is not the bottleneck | **yes** | Phase 5: YOLOX recall 1.00 / precision 1.00 / 20.7 ms on 17 verified images |
| A wrong UI control is never clicked | **yes** | Phase 6: explicit targets/negatives, fuzzy capped below threshold, focus guard refuses decoys |
| No audio leaves the machine outside a wake-triggered turn | **yes** | Phase 1 tests + Phase 7 audit |
| No raw audio on disk | **yes** | `pcm_to_wav` → `BytesIO`; static guard |
| No secret value in any durable file | **yes** | Phase 8 audit: 0 hits |
| No PII in logs, including direct `LOG.*` | **yes** | Phase 7 handler filter |
| No undefined names / no syntax errors / no BOM | **yes** | Phase 8 checker: 0 findings |
| Every tool has a risk tier and destructive ones are gated | **yes** | 51/51, three `outbound_destructive` |
| No regression | **yes** | 207 passed, selftest 10/10 |

## 9. Remaining limits (stated plainly)

1. **The `asyncio` bug is fixed but the streaming path is still unexercised
   against Deepgram.** There is no credential-free way to drive a real
   `wss://api.deepgram.com` session, and Phase 4 deliberately does not use this
   class for final transcription. What is proven is that it now fails as a normal
   network error rather than `NameError`. The method's *success* path is
   **unverified**.
2. **Three live suites are excluded and not passing.** `test_phase2_speaker.py`
   and `test_phase2_quality_gate.py` need SAPI voices beyond the installed
   David/Zira and `pyttsx3`, which is not installed; `test_aec_protocol.py` needs
   a real loopback device and a cloud call. They are excluded by name in the
   command above, not silently skipped, and were not run.
3. **The undefined-name checker is conservative.** It accepts any name bound
   anywhere in a file, so a genuinely undefined name that coincides with a local
   in an unrelated function would be missed. It is a net for the specific
   "called a function that does not exist" class, not a type checker.
4. **The model-id test is a denylist of four known strings.** A newly added model
   literal would pass. The stronger property — "models are read from
   `providers.yaml`" — is enforced by the fact that the routers build from config,
   but not structurally prevented.
5. **Hardware-dependent behaviour remains unverified here**: no live camera
   benchmark, no live WhatsApp/Spotify/Meet click, no MV3 extension connection.
   Each is recorded in its own phase report (§9 of phases 5, 6, 7). Phase 8 does
   not change that; it only proves the code paths that *can* run do run and fail
   loudly when they cannot.
6. **`.env` still holds non-secret settings** (`BUGGU_VOICE`, `BUGGU_USER_NAME`,
   `WAKE_HOTKEY`) and blank key lines with a pointer comment. That is intended.
   The DPAPI backup at `data/.env.keyring_backup.dpapi` (450 bytes) still exists;
   deleting it is a user decision, not a release step.
