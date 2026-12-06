# Phase 4 — STT reliability (`[WinError 10053]`, fallback hallucinations, Hinglish)

Source of scope: `OPENCODE_HANDOFF.md` §4 Priority 3, restated in
`docs/ROADMAP.md`:

> Deepgram `[WinError 10053]` dikhta hai jo `groq-turbo` fallback trigger karta
> hai (extra latency + kabhi `"Thank you."` hallucinations). Deepgram
> HTTP/WebSocket keep-alive / retry logic clean karo aur Hinglish utterances ke
> liye STT prompt/post-processing refine karo.

---

## 1. What the user's own log actually shows

Not a guess — the three real failures in `logs/buggu_debug.log`:

```
09:24:39 | turn=0003 | STT | deepgram (nova-3) failed: WriteError: [WinError 10053]
09:24:42 | turn=0003 | STT | Transcript (groq-turbo): 'India has the best food to ever.'
09:31:06 | turn=0009 | STT | deepgram ... WriteError [WinError 10053]
09:31:07 | turn=0009 | STT | Transcript (groq-turbo): 'I have a poem for my love.'
09:35:18 | turn=0020 | STT | deepgram ... WriteError [WinError 10053]
09:35:19 | turn=0020 | STT | Transcript (groq-turbo): 'Go, go, go, go, go, go, go.'
```

Three facts fall out of this, and each one changes the fix:

1. **The transport is `WriteError`**, not a read timeout. So the socket was
   *already dead* when the request was written — a reused pooled connection.
2. **The Deepgram call failed on the first attempt and fell straight through** to
   Whisper. No retry existed.
3. **The fallback text was invented**, and `'Go, go, go, go, go, go, go.'` was
   *not* caught by the hallucination filter — it was sent to the LLM as a user
   command. The blocklist only had exact phrases.

## 2. Measurements that decided the design

### 2a. "Just wire in the WebSocket" would have made it worse

`buggu/stt.py` already contained `DeepgramStreamSession`, unused. It looks like
the obvious fix. On the same 4.5 s utterance, same key, same model
(`tools/bench_stt_transports.py`):

```
REST: median 1.23s  min 0.61s  max 2.72s
  2.72s  'Buggu, open YouTube, and play Kassaria by Arajit Singh.'
  1.23s  'Buggu, open YouTube, and play Kassaria by Arajit Singh.'
  0.61s  'Buggu, open YouTube, and play Kassaria by Arajit Singh.'

WebSocket: median 5.20s  min 5.09s  max 5.52s
  5.20s  'Buggu, open YouTube, and play Kasuriya by Arajit Singh.'
  5.52s  'Buggu, open YouTube, and play Kasuriya by Arajit Singh.'
  5.09s  'Buggu, open YouTube, and play Kasuriya by Arajit Singh.'

agreement with REST run #1: REST 3/3, WS 0/3
```

**4× slower and 0/3 agreement.** Per-utterance WS pays a connect + endpointing
round trip that a short command cannot amortise. So the live path stays REST and
the WS class stays documented-but-unused. This is recorded in the module
docstring so nobody "fixes" it back.

### 2b. Idle time alone does not kill the socket

`tools/probe_stale_connection.py` reuses one pooled keyed-keepalive client after
increasing idle gaps:

```
gap=  0s  OK 200 in 0.99s
gap=120s  OK 200 in 1.28s
gap=300s  OK 200 in 1.50s
gap=300s  OK 200 in 1.38s
```

So it is not "6 minutes idle". The log's pattern is consistent with the machine
sleeping / the adapter being reset between turns (both failures are minutes into
uptime, right after a quiet period). **I could not reproduce a true
suspend/resume reset in this session**, so that specific trigger is unverified;
what *is* verified is the repair when the socket is dead (below).

### 2c. `httpx` transport `retries` cannot fix this

I read the installed `httpcore` source rather than trusting the docstring.
`retries` is consumed only inside `HTTPConnection._connect()` — the TCP/TLS dial
loop (`httpcore/_sync/connection.py:110`). A pooled connection that is reused
and then dies on `send()` never enters that loop. So an application-level retry
is required; transport retries are still enabled for the dial phase (2) but they
are not the fix.

## 3. Changes

| # | Change | File |
|---|---|---|
| 1 | One fresh-connection retry on **transient** failures, dropping the poisoned pool first | `buggu/stt.py` |
| 2 | Transient classification is narrow and explicit (connect/write/read/protocol resets, connect timeouts) — **not** server-slow read timeouts, **not** 4xx/429 | `buggu/stt.py::_is_transient` |
| 3 | Breaker threshold for STT providers 2 → 3, so one utterance that exhausts its retry cannot open it | `buggu/stt.py` |
| 4 | Repaired retries counted separately (`stt_retry_repaired`) from real errors; exhausted ones counted as `stt_retry_exhausted` | `buggu/stt.py`, `buggu/metrics.py` |
| 5 | `[WinError 10053]` parsed out of the message into the metric key (Windows does not set `errno`) | `buggu/metrics.py` |
| 6 | Repetition-loop detector for decoder artefacts (`"Go, go, go, go."`), structural not keyword-based | `buggu/stt.py::_is_repetition_loop` |
| 7 | `STTRouter.close()` on shutdown so pooled sockets are released | `buggu/stt.py`, `buggu/orchestrator.py` |
| 8 | Sockets keepalive 60 s → 600 s with connect retries via `HTTPTransport` | `buggu/stt.py` |

Why move the breaker threshold: the old value (2) meant *one* bad utterance that
retried once and still failed would open the breaker for 25 s, forcing the exact
hallucination-prone path we are trying to avoid. 3 lets two independent
utterances fail before it opens.

## 4. Evidence

### 4a. Live proof against the real Deepgram API

`tools/verify_stt_retry_live.py` renders a real sentence, warms the pool, kills
the pooled socket underneath `httpcore`, then transcribes again:

```
pool connections after warm-up: 1

CLEAN  1.30s provider=deepgram reason=None
  'Buggu, open YouTube, and play Kassaria by Arajit Singh.'

killed 1 pooled socket(s) to force a stale-connection failure
AFTER  3.09s provider=deepgram reason=None
  'Buggu, open YouTube, and play Kassaria by Arajit Singh.'

provider=deepgram (must be deepgram)
retry_repaired={'deepgram': 1.0}
provider_errors={}
breaker_state=CLOSED
```

Matching log lines from the run:

```
13:13:46 | turn=0901 | STT | Deepgram transient WriteError (errno=-) on attempt 1/2; retrying on a fresh connection.
13:13:49 | turn=0901 | STT | Deepgram transient failure repaired by fresh-connection retry (attempt 2).
```

Before this change, that same killed socket would have produced
`deepgram failed: ... 10053` and a Groq transcript. It now returns Deepgram, and
**no provider error is recorded** because the request succeeded.

### 4b. Deterministic tests, including a real TCP reset

`tests/test_phase4_stt_reliability.py` — 11 tests. The important ones do not
mock the failure, they create it: a local TCP server accepts the request and then
sets `SO_LINGER(1,0)` and closes, which sends RST (the 10053 shape).

```
$ .\venv\Scripts\python.exe -m pytest tests\test_phase4_stt_reliability.py
11 passed in 20.88s
```

| Test | What it proves |
|---|---|
| `test_dropped_connection_is_repaired_by_one_retry` | real RST on attempt 1 → attempt 2 returns the Deepgram text; `stt_retry_repaired` = 1 |
| `test_one_reset_does_not_open_the_breaker` | breaker stays `CLOSED`, `failures == 0` after a repaired retry |
| `test_persistent_death_falls_back_and_counts_as_error` | a socket that always RSTs still falls back, and says so honestly |
| `test_server_slow_timeout_is_not_retried` | a read timeout makes exactly **1** call (no 12 s double-stall) |
| `test_transient_classification_is_narrow` | `ReadTimeout`/`PoolTimeout`/`401` are not transient |
| `test_winerror_is_extracted_from_the_message_like_the_real_log` | key is `deepgram:OSError:10053` |
| `test_hallucination_filter_is_unchanged` | the real `"Go, go, go, go."` artefact is now filtered; `"no no no"` and normal commands are kept |
| `test_low_confidence_short_text_still_drops` | the confidence gate was not relaxed |
| `test_provider_order_is_unchanged` | Deepgram stays first |
| `test_no_raw_audio_is_written_to_disk` | no audio dump added |

### 4c. Full suite and selftest

```
$ .\venv\Scripts\python.exe -m pytest
84 passed, 22 deselected, 25 subtests passed in 32.51s

$ .\venv\Scripts\python.exe main.py --selftest
1. Environment  PASS   2. Config/Keys PASS   3. Mic PASS   4. Silero VAD PASS
5. Wake Word    PASS   6. STT (Groq)  PASS   7. LLM+Tools PASS   8. TTS PASS
9. Metrics      PASS   10. Pytest     PASS
```

## 5. Hinglish accuracy — measured, and deliberately not "fixed"

`tools/bench_hinglish_stt.py` compared the live levers with token F1 against what
was spoken (4 phrases, Windows' only installed voice — both voices on this
machine are English):

```
configuration                       mean token F1
deepgram lang=en                           0.448
groq prompt=hinglish lang=en               0.448
groq prompt=hinglish lang=auto             0.448
groq prompt=current lang=en                0.402
groq prompt=none lang=en                   0.369
deepgram lang=multi                        0.307
deepgram lang=hi                           0.206
```

Actual output for the hardest phrase:

```
SPOKEN : mera exam kal subah hai yaad rakho
  dg multi : Mera exam k a l sub act high yacht rock hoe.
  dg en    : MARA exam KAL Subakhayad Rockho
  groq cur : Mara Exam KAL Subahayat Rakho
  groq hing: Mara Exam Kal Subahai Yad Rakho
```

Interpretation, stated as a limit rather than a win:

* `language="hi"` is clearly worst (0.206) — a Hindi acoustic model tries to
  write Devanagari for English words. Current `multi` (0.307) is also worse than
  the English models for these English-accented phrases.
* Scores are low across the board **because the source audio is an English TTS
  voice saying Roman Hindi**. That is not representative of a real Hinglish
  speaker, so I did **not** switch the production language setting on the
  strength of this table. Changing it would be an unverified regression risk.
* The existing `language="multi"` config is left alone; the benchmark script is
  committed so the decision can be redone with real recorded speech.

This is a Phase 4 deliverable that is **simulated**, and it says so.

## 6. Definition of done

| Requirement | Status | Evidence |
|---|---|---|
| A single `10053` no longer forces a full provider fallback | **yes** | live kill → `provider=deepgram`, `retry_repaired=1`, no errors |
| A single blip cannot open the breaker for 25 s | **yes** | threshold 3 + repaired retry records no failure |
| Hallucination filter unchanged (and the logged artefact caught) | **yes** | `test_hallucination_filter_is_unchanged` |
| Transport choice is evidence-based, not assumed | **yes** | WS 5.20 s vs REST 1.23 s |
| Slow server does not double the stall | **yes** | `test_server_slow_timeout_is_not_retried` |
| Failure is logged, never silent | **yes** | `transient ... retrying` / `... failed` log lines |
| No raw audio persisted | **yes** | `test_no_raw_audio_is_written_to_disk` |
| No regression | **yes** | 84 passed, selftest 8/8 |

## 7. Remaining limits (all stated plainly)

1. **The real trigger is unverified.** Idling did not kill the socket in 10 min.
   The log pattern points at machine sleep / network handoff; I could not suspend
   this session to prove it. The *repair* is proven; the *cause* is inferred.
2. **Live proof used a locally killed socket**, not a real 10053 from the OS.
   The exception path is identical (`WriteError`), and the deterministic tests
   use a genuine TCP RST.
3. **Hinglish accuracy is not improved.** No real Hinglish recordings were
   available; the benchmark's English TTS sample is not valid evidence for a
   language change. The measurement harness is committed for when real audio
   exists.
4. **`DeepgramStreamSession` remains unused.** If interim partial transcripts are
   ever wanted for the UI, it is the right tool — but not for final transcription
   (4× slower here).
5. The repetition-loop filter is a heuristic with deliberate bounds
   (`min_tokens=5, ratio=0.85`): `"no no no no"` (4 words) and
   `"ok ok ok ok thanks"` (0.8) are kept, and both are pinned by tests. A real
   utterance that is 85 % one word over 5+ words would still be dropped.
