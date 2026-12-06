# Wake word: what it is, what it costs, what it does not do

The wake word is **local**. Nothing leaves the laptop until a keyword match opens
a capture window. That has not changed. What changed in this work is that every
claim below is now measurable and has a number attached, and three things that
used to be wrong are fixed.

A single sentence summary: **offline Whisper `base.en` detects the wake word
locally with no cloud and no key, at about 0.8 s decode and ~3 s of CPU per
phrase; it costs nearly nothing while you are quiet, and costs real CPU while
speech is playing.**

---

## 1. The engine

| | |
|---|---|
| Engine | `faster-whisper` `base.en`, int8, CPU |
| Where it runs | worker thread inside `buggu/wake/whisper_gate.py`, never the DSP thread |
| Model path on this machine | `…\cache\huggingface\hub\models--Systran--faster-whisper-base.en\snapshots\3d3d5dee…` |
| Config | `BUGGU_WAKE_ENGINE`, `BUGGU_WAKE_WHISPER_MODEL`, `BUGGU_WAKE_WHISPER_SILENCE_END_SEC`, `BUGGU_WAKE_CPU_THREADS` |
| Cloud calls | none — verified by `tests/test_phase10_wake_and_latency.py::test_wake_gate_module_exposes_no_cloud_calls` |

Phrase boundaries come from Silero VAD, which the DSP worker already runs;
Whisper only ever sees a whole phrase plus ~0.55 s of trailing silence so the last
syllable is complete.

---

## 2. What was actually broken

These were real defects, found by measuring, not by reading the code.

**The startup notice named the wrong engine.** `main.py` decided what to print
from `PICOVOICE_ACCESS_KEY`, so on this laptop — where Whisper was live and
hearing the wake word — it printed *"wake word offline, using the hotkey
fallback"*. The notice now reads the `DSPWorker` that actually started and has
three levels: `ok` (prints the engine, model and model path), `warn` (stderr,
when a spoken engine failed), `loud` (banner + `LOG.critical`, when there is no
spoken engine **and** no hotkey, i.e. the orb is the only way in).
Verify without opening a window: `python main.py --wake-status`.

**Layer 5 of `--selftest` could pass while the gate heard nothing.** It checked
that a model *file* existed and ran a regex. It now replays five committed WAVs
through the real `process()` path with the real Silero VAD and the real model,
and passes only when both positives fire and all three negatives do not:

```
engine=whisper:base.en; model=<path>; decode=808ms avg over 4 decode(s);
positives 2/2, negatives 3/3; heard='Hey Buggo, are you there?'
```

**The gate's own CPU accounting was wrong by ~50×.** `_decode` used
`time.thread_time()`, which only counts the calling thread; ctranslate2 runs on
its own pool, so a ~800 ms decode reported ~16 ms. It now uses
`time.process_time()`. This mattered: the first pre-filter decision was about to
be made on numbers that were 50× too small.

Two smaller ones: a duplicate init block referenced `_window`/`_hop` before they
existed (swallowed by a broad `except`, surfacing only as
`error="init_error:AttributeError"`), and the 2 s cooldown was stamped in
`process()` rather than when the decode decided, so two segments could both fire.

---

## 3. Measured cost on this machine

Reproduce with:

```
python tools/bench_wake_gate.py --seconds 30
python tools/bench_wake_gate.py --seconds 30 --cpu-threads 2
```

Raw output: [`docs/WAKE_GATE_MEASUREMENTS.json`](WAKE_GATE_MEASUREMENTS.json).
Machine: 16 logical CPUs, Python 3.13.12, `base.en` int8, auto threads.

| condition | decodes / 30 s | segments/h | CPU (% of one core) | decode p50 | decode p95 |
|---|---|---|---|---|---|
| silence (room tone) | 0 | 0 | **1.5 %** | — | — |
| speech, natural pauses | 5 | 600 | **64 %** | 786 ms | 818 ms |
| speech-heavy ("youtube") | 5 | 600 | **66 %** | 794 ms | 856 ms |

**"youtube" is simulated.** This machine has no `ffmpeg` and its YouTube CDN is
unreachable, so the condition is concatenated Edge-TTS sentences separated by
1.2 s gaps. It measures speech density, not a specific video.

The bench *generates its test audio* with Edge-TTS, which does make a network
call ("text to speech" to Microsoft) before the measurement starts. That is the
harness only: the gate under test stays offline, and the committed fixtures used
by `--selftest` are made with Windows SAPI, which needs no network at all.

### Three measurements that changed the design

**(a) Decode cost does not depend on length.** Measured 0.5 s → 31 s of input:

| input | wall | CPU |
|---|---|---|
| 0.5 s | 835 ms | 3047 ms |
| 3 s | 842 ms | 3062 ms |
| 12 s | 773 ms | 2906 ms |
| 31 s | 842 ms | 3234 ms |

Whisper pads every input to a 30 s mel window, so one decode is one encoder pass
regardless of content. **The originally planned "trim each segment to 3 s"
pre-filter would have saved nothing and lost the wake word.** It was measured,
found useless, and removed rather than shipped. (`chunk_length` was tried too:
no gain, and it breaks inputs longer than the chunk.)

**(b) Unbroken speech is never decoded at all.** A phrase only closes after
`silence_end_sec` (0.55 s) of quiet. 20 s of speech with no pause produced
**0 decodes**. That is a correctness limitation, not a CPU one: a wake word
spoken over a talk track or a call is missed. Sliding 1 s windows do recover it
(measured: the wake word found at 4 overlapping offsets), but at ~1 decode per
second, ~10× the steady-state cost. I tried a bounded version (force-close the
run every N seconds); it **split words at the cut and made detection worse**
(`fired=True` → `False` on the same audio), so it was not shipped. This is
documented as a limitation, not silently changed.

**(c) The only real lever is thread count.** `cpu_threads`, measured on a 3 s
window:

| threads | wall | CPU |
|---|---|---|
| 1 | 1408 ms | 1594 ms |
| 2 | 919 ms | 2031 ms |
| 3 | 745 ms | 2172 ms |
| 4 | 627 ms | 2516 ms |
| auto (default) | ~800 ms | ~3000 ms |

Confirmed end-to-end, 30 s conditions:

| threads | speech CPU | youtube CPU | decode p50 |
|---|---|---|---|
| auto (0) | 64 % | 66 % | ~790 ms |
| 2 | **43 %** | **42 %** | ~1065 ms |

So `BUGGU_WAKE_CPU_THREADS=2` cuts wake-gate CPU by roughly a third at the cost
of ~280 ms of latency. **Default stays `0` (auto)**, because changing it silently
would regress wake latency, which is the thing users notice. This is a documented
trade-off, not a hidden optimisation.

`tiny.en` is not recommended: it is cheaper (~394 ms wall, ~1516 ms CPU) but it
only passed 1/2 committed positives — it transcribed "Buggu pause kar" as *"But
the pause car."* A gate that misses a third of phrases is not a cheaper gate.

---

## 4. Wake → earcon latency

Two numbers, because they answer different questions. Measured by
`tools/wake_live_test.py` while driving the real callback path with a fixture:

| measurement | value |
|---|---|
| last speech frame → earcon starts | **~1343 ms** |
| segment submitted → earcon starts | **~767 ms** |

The difference (~0.55 s) is the `silence_end` wait, which is unavoidable: the
gate cannot know the phrase ended until the user stops talking. The second number
is what a faster model or more threads would shrink; the first is what the user
actually feels.

In the running app this is recorded as `WAKE_LAT` with a turn ID, and exported as
`wake_latency_fired(1h)` p50/p95.

---

## 5. How many segments reach the local Whisper, and does anything reach the cloud

- **Segments per hour** are counted locally (`wake_segments_local(1h)`,
  `decoded`, `skipped`) and shown by `python main.py --metrics`.
  Measured in the bench: **~600 segments/hour** in both speech conditions.
- **Cloud audio without a local wake** is counted by cause
  (`cloud_without_wake(1h)`). `idle_vad` and `sleep_vad` must stay at **0** — the
  Phase 1 rule is unchanged. `followup` is not a violation (the user is already
  mid-conversation) and is counted separately.
- `--metrics` also prints `wake_decode(1h)` p50/p95, `wake_decode_cpu(1h)`, and
  `wake_outcome(1h)` (fired vs rejected), and says **"no data"** rather than a
  confident `0 ms` when the window is empty.

---

## 6. The fixtures (and what they do not prove)

`assets/wake_fixtures/` holds five committed WAVs (≈420 KB total), rebuildable
byte-for-byte with `python tools/make_wake_fixtures.py`:

| file | expectation | why |
|---|---|---|
| `positive_hey_buggu.wav` | fires | greeting + wake word, male voice (David) |
| `positive_buggu_pause_kar.wav` | fires | wake word + Hindi command, female voice (Zira) |
| `negative_hey_google.wav` | silent | same greeting, different name |
| `negative_background_speech.wav` | silent | continuous speech, no wake word |
| `negative_silence.wav` | silent | **room tone, not digital zeros** |

The silence fixture is noise with a faint 50 Hz hum on purpose: digital zeros are
rejected by the energy floor before Whisper is called, so they would pass the
test while proving nothing about the VAD or the model.

**These are synthetic speech, not a recording of a person.** SAPI voices on this
machine produced: David → *"Hey Buggo, are you there?"*, Zira → *"Bugga Paws
car"*. They prove the DSP + VAD + Whisper path hears a spoken wake word. They do
**not** prove it hears *your* voice through *your* microphone.

---

## 7. The live test you have to run

```
python tools/wake_live_test.py
python tools/wake_live_test.py --list-devices
```

It asks for **20 normal-voice attempts, 20 quiet-voice attempts, 20 attempts with
YouTube playing, then 15 minutes of ambient** (say nothing; every wake is a false
wake). Enter starts an attempt, `s` skips, `q` quits and still writes the report.

Output goes to `docs/WAKE_LIVE_TEST.json`: hit rate, miss count, speech→earcon
p50/p95 per phase, and false wakes per hour. No audio is written to disk and
nothing is uploaded — the buffer is decoded in memory and discarded, and the
report contains counts, latencies and the device name only, never transcripts.

I have not run it. It needs a human voice and a human judgement about whether an
attempt was real; see the report for what this machine's synthetic numbers cannot
tell you.

---

## 8. Using it

```powershell
# Is the wake word actually on?
python main.py --wake-status

# What does it cost right now?
python main.py --metrics

# Cut CPU a third, if you do not mind ~280 ms more latency
$env:BUGGU_WAKE_CPU_THREADS = "2"

# Turn the spoken wake word off entirely (hotkey / orb only)
$env:BUGGU_ENABLE_WAKE_GATE = "false"
```
