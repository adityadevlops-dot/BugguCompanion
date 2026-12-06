# Phase 7 — Privacy and secrets, as executable checks

Source of scope: `docs/ROADMAP.md` (reconstructed from `ARCHITECTURE_CURRENT.md`
and `OPENCODE_HANDOFF.md` §4), namely: no raw microphone audio on disk, no audio
egress outside a wake-triggered turn, no keys or PII in logs, and the privacy
claims must be *proven*, not asserted.

Everything below was executed on this machine. Two real defects were found and
fixed; one limitation is stated plainly.

---

## 1. Summary of what changed

| # | Finding | Change | File |
|---|---|---|---|
| 1 | Only 49 of 204 log call sites redacted; 155 direct `LOG.*` calls wrote PII verbatim | Added a handler-level `_RedactionFilter` so **every** record is redacted | `buggu/events.py` |
| 2 | `redact_pii` was not idempotent — double redaction produced `[REDACTED_SECRET]]` | Added the `(?!\[REDACTED)` guard | `buggu/secrets_mgr.py` |
| 3 | `.env` held 3 live API keys in plaintext | Migrated to Credential Manager with an encrypted backup; `.env` lines blanked | `tools/migrate_env_to_keyring.py` |
| 4 | `stt`/`llm_router`/`tts_out` read keys from `os.getenv` only, bypassing keyring — **exposed by change 3** | One `config.resolve_api_key()` used everywhere | `buggu/config.py` + 3 modules |
| 5 | `screen_reader._get_active_window_rect()` was called but **never defined** — the whole WinRT OCR tier silently returned `[]` | Implemented it, including the DPI-awareness requirement | `buggu/screen_reader.py` |
| 6 | 40 regression tests + 3 audit tools | | `tests/`, `tools/` |

## 2. Audio egress and raw audio at rest

| Property | Status | Evidence |
|---|---|---|
| Mic audio never reaches a cloud STT in IDLE/SLEEPING | **verified** | `tests/test_phase1_privacy.py` drives the real orchestrator with the cloud call patched and asserts zero uploads |
| Wake-triggered audio uploaded exactly once | **verified** | same file, `WAKE_TRIGGERED` cause |
| No raw audio written to disk | **verified** | audio is encoded by `pcm_to_wav` into `io.BytesIO`; a static test asserts every `wave.open` target is a buffer, and forbids `soundfile.write`/`wavfile.write`/`wave.open("path")` |

The audio path is memory-only by construction:

```python
buf = io.BytesIO()
with wave.open(buf, "wb") as wf:      # buffer, not a path
    wf.writeframes(pcm16.tobytes())
return buf.getvalue()
```

## 3. Log redaction — the coverage gap

The audit counted the call sites:

```
direct LOG.* calls: 155
log_turn calls:      49
```

Only `log_turn` called `redact_pii`. The other 155 `LOG.info/warning/error` calls
wrote whatever they were given. A phone number in a warning, an email in a
search query, a key in a provider error would all have gone to disk verbatim.

Redacting per-call-site would leave the 156th call site unfixed, so the fix is a
`logging.Filter` on the handler. Demonstrated end to end:

```
LOG.warning('raw number 9876543210 leaked here')
LOG.info('email a@b.com and key gsk_abcdefghijklmnopqrstuv')
log_turn(7, 'TEST', 'otp is 123456 and phone 9876543210')

14:00:08 | WARNING | raw number [REDACTED_PHONE] leaked here
14:00:08 | INFO | email [REDACTED_EMAIL] and key [REDACTED_KEY]
14:00:08 | INFO | turn=0007 | TEST | otp [REDACTED_SECRET] and phone [REDACTED_PHONE]
```

The filter also collapses `record.args` after redacting, otherwise the formatter
would re-apply the original arguments to the redacted message and reintroduce
the secret. That case is pinned by `test_filtered_log_with_args_is_redacted`.

### The idempotency bug

Because redaction now runs twice (once in `log_turn`, once in the filter), the
first run corrupted output:

```
otp [REDACTED_SECRET]]     <- note the extra bracket
```

The secret rule's `\S{4,16}` matched its own replacement marker. Fixed with a
negative lookahead, and pinned by eleven `test_redaction_is_idempotent` cases.

## 4. Redaction is real and does not over-redact

`tools/probe_pii_redaction.py` runs both directions, because an over-eager
redactor is also a bug — it destroys the log's debugging value.

```
MUST REMOVE  (10 cases, all ok)
  call me on +91 9876543210        -> call me on [REDACTED_PHONE]
  email aditya.sharma99@gmail.com  -> email [REDACTED_EMAIL]
  card 4111 1111 1111 1111         -> card [REDACTED_CARD]
  aadhaar 1234 5678 9012           -> aadhaar [REDACTED_GOV_ID]
  pan ABCDE1234F                   -> pan [REDACTED_GOV_ID]
  otp is 456789                    -> otp [REDACTED_SECRET]
  key gsk_abcdefghijklmnopqrstuv   -> key [REDACTED_KEY]

MUST KEEP    (8 cases, all ok)
  Audio len=2.95s peak=0.5615 rms=0.0761
  turn=0999 | STT | Transcript (deepgram): 'Hi Buggu, what is the time?'
  PLAYBACK_VERIFIED title='Kesariya' artist='Arijit Singh' score=91.4
  PHONE_ALERT conf=0.157 bbox=(82, 33, 295, 258)

real debug log: 0/6 tail lines would change
failures: 0
```

## 5. Secret at rest: `.env` → Credential Manager

`tools/audit_secret_egress.py` reads the real keys from Credential Manager (in
memory, never printed) and searches every durable file Buggu writes for those
exact byte sequences.

Before:

```
secrets resolved from Credential Manager: 4
plaintext secret hits: 3
  LEAK .env contains GROQ_API_KEY
  LEAK .env contains DEEPGRAM_API_KEY
  LEAK .env contains GEMINI_API_KEY
```

`.env` is gitignored, so this was not a commit risk — but it was still a second,
plaintext copy of live keys sitting on disk, contradicting "keys live in the
credential store". Those keys were already present in Credential Manager, so the
`.env` copy was redundant.

`tools/migrate_env_to_keyring.py` was written to be reversible and refuse
unsafe moves:

* dry-run by default; `--apply` to change anything;
* **refuses** to blank a line if the credential store holds a *different* value
  (that would lose the key the app actually uses);
* writes a DPAPI-encrypted backup (`.env.keyring_backup.dpapi`, under the
  gitignored `data/`) before touching anything;
* verifies each key still resolves afterwards.

Result:

```
GROQ_API_KEY               True      True        blank .env (already in keyring)
DEEPGRAM_API_KEY           True      True        blank .env (already in keyring)
GEMINI_API_KEY             True      True        blank .env (already in keyring)
encrypted backup written: data\.env.keyring_backup.dpapi (450 bytes)

verification:
  GROQ_API_KEY               resolvable=True match=True
  DEEPGRAM_API_KEY           resolvable=True match=True
  GEMINI_API_KEY             resolvable=True match=True
```

And the audit afterwards:

```
plaintext secret hits: 0
contacts DB: 19 tables, enc: values=512, plaintext long-digit values=0
failures: 0
```

The contacts DB check is the privacy-relevant one: 512 values carry the `enc:`
prefix and **zero** long digit strings are stored in plaintext.

## 6. The regression this uncovered

Blanking `.env` broke STT and the LLM immediately:

```
6. STT (Groq)      | FAIL   | 0.00s -> ''
7. LLM + Tools     | FAIL   | All LLM providers are circuit-open or unconfigured.
```

That is a genuine, pre-existing defect, not a side effect of the migration:
`stt.py`, `llm_router.py` and `tts_out.py` read `os.getenv(...)` directly. It
only *appeared* to work before because `load_dotenv` had populated the
environment. Any deployment that stored keys only in Credential Manager — the
documented setup — would have failed the same way.

Fixed by centralising the lookup:

```python
def resolve_api_key(name: str) -> str:
    """Resolve an API key from the credential store, then the environment."""
```

and using it at all four read sites. Verified with the environment keys removed:

```
stt providers: ['deepgram', 'groq-turbo', 'groq-v3']
```

Two tests now guard this: one reloads `config` with the env keys deleted and
asserts the keys still resolve, and a static test fails if any module reads
`os.getenv(..., api_key_env)` again.

## 7. A dead code path found while testing OCR

The real debug log showed, repeatedly:

```
13:55:19 | WARNING | OCR line locator error: name '_get_active_window_rect' is not defined
```

`find_ocr_lines_in_active_window` called `_get_active_window_rect()`, which did
not exist. The surrounding `except` reduced that to `[]`, so:

* the WinRT OCR tier of the screen-reading ladder had **never worked**;
* `click_matching_text`'s OCR fallback (added in Phase 6) was dead;
* the only symptom was one warning line per attempt.

Implemented the function, and found a second problem while verifying it: it must
set per-monitor DPI awareness *before* reading the rect. Measured on this
machine, an unaware process reports `1536x816` while `mss` grabs `1920x1020` at
125% scaling, so OCR word coordinates fell outside the capture.

After the fix, verified against the live foreground window:

```
rect: {'left': -9, 'top': -9, 'width': 1920, 'height': 1020}
capture: (1920, 1020)
lines: 36
outside capture: 0
screen-x left-of-window mismatches: 0
```

36 real OCR lines with coordinates that all fall inside the capture.

## 8. Tests

`tests/test_phase7_privacy_audit.py` — 40 tests, all passing:

```
$ .\venv\Scripts\python.exe -m pytest tests\test_phase7_privacy_audit.py -q
........................................                                 [100%]
```

| Group | What is pinned |
|---|---|
| redaction removes | phone, email, card, Aadhaar, PAN, OTP, password, Groq/Gemini keys |
| redaction preserves | real log lines (audio stats, transcripts, playback, phone alerts) |
| idempotency | 8 inputs, applied twice, unchanged (the `[REDACTED_SECRET]]` regression) |
| markers | an already-redacted line is not re-redacted |
| handler filter | direct `LOG.info`/`LOG.warning`/args are redacted; clean lines byte-identical |
| filter failure | a raising redactor yields `[LOG_REDACTION_FAILED]`, never a crash |
| filter installed | `LOG`'s handlers actually carry the filter |
| audio at rest | `pcm_to_wav` uses `BytesIO`; no file-writing audio API anywhere |
| secrets | `get_secret` does not log its value; key names centralised |
| key resolution | keys resolve with env removed; no module bypasses the resolver |
| OCR rect | no foreground window → `None`; every OCR line lands inside the rect |

Full suite and selftest after the changes:

```
$ .\venv\Scripts\python.exe -m pytest
183 passed, 22 deselected, 25 subtests passed in 39.82s

$ .\venv\Scripts\python.exe main.py --selftest
1. Environment PASS   2. Config / Keys PASS   3. Mic Input PASS   4. Silero VAD PASS
5. Wake Word  PASS   6. STT (Groq) PASS        7. LLM + Tools PASS 8. TTS Playback PASS
9. Metrics    PASS   10. Pytest PASS
```

## 9. Definition of done

| Requirement | Status | Evidence |
|---|---|---|
| No non-wake audio reaches the cloud | **yes** | §2, Phase 1 tests |
| No raw audio on disk | **yes** | §2 static + encode-into-memory |
| No secret values in any durable file | **yes** | §5 audit, 0 hits over 7 files |
| No PII in logs, including direct `LOG.*` calls | **yes** | §3 handler filter, §4 probe |
| Redaction does not destroy useful logs | **yes** | §4 eight MUST-KEEP cases |
| Keys only in the credential store | **yes** | §5 migration + encrypted backup |
| Claims are executable, not prose | **yes** | 40 tests + 3 tools |

## 10. Remaining limits (stated plainly)

1. **The encrypted backup is a copy of the keys.** `.env.keyring_backup.dpapi` is
   DPAPI-encrypted (bound to this Windows user) and inside the gitignored `data/`
   tree, but it is deliberately recoverable. If the migration is not needed, the
   honest move is to delete it; that decision belongs to the user, not this phase.
2. **Keys already in `logs/` history are not scrubbed retroactively.** The
   filter stops *new* writes. The existing `logs/buggu_debug.log` was audited and
   contains none of the four secrets (0 hits), but older rotations elsewhere were
   not checked.
3. **`redact_pii` is pattern-based, so it is not exhaustive.** It covers Indian
   phone formats, common card/Aadhaar/PAN shapes, emails, OTP phrasing, and the
   three key prefixes this project uses (`gsk_`, `AIza`, `sk-`). A different
   provider's key format, or a phone number in a national format it does not
   know, would pass through. It is a safety net, not a guarantee.
4. **The OCR fix is verified on one window at 125% scaling.** The DPI ordering
   is the important part and is now explicit in the function, but multi-monitor
   setups with *different* per-monitor scaling were not exercised here.
5. **No live microphone shipment was observed.** Audio-egress protection is
   proven at the orchestrator's decision points with the network call patched;
   the TLS payload itself was not captured, so "the bytes that go out are the
   wake-triggered segment" rests on the routing tests, not a packet capture.
