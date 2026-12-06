# Secrets notes: what to rotate, and when

This answers one question: **if `tools/scrub_logs.py` finds a secret in a log
that lived in OneDrive, which keys do I have to rotate?**

Short version: **any key whose real value appears in any rotated log is
compromised. Rotate it, in this order.**

---

## 1. Why OneDrive makes this urgent

A log file in this project is not a private file.

Until the project moved (see `docs/MIGRATION.md`), `logs/` sat inside
`C:\Users\adity\OneDrive\Desktop\buggu`. OneDrive syncs it to Microsoft's
servers, keeps **version history**, and — depending on the account — can share
it. Deleting the local file does **not** remove the copies already uploaded, and
the version history keeps previous contents recoverable for weeks.

So the threat model is not "someone reading my disk". It is "a copy of this file
exists somewhere I do not control, and it may persist after I delete the
original". That is why a secret in a log is treated as leaked even if the log is
gone from disk.

There is a second, quieter risk: the four `.dpapi` blobs and the encrypted
`buggu_memory.db` are machine-bound, so they are useless elsewhere — but an API
key in a log is portable. It works from any machine. That asymmetry is what
makes key material the thing to rotate.

## 2. What `scrub_logs.py` actually proves

Two layers, and they are not equally strong:

| Layer | What it finds | How much to trust it |
|---|---|---|
| exact value from Credential Manager | your real key, byte for byte | **authoritative** — if it says the key is there, it is there |
| provider prefix (`gsk_`, `AIza`, `sk-or-`, `csk-`, `sk-`, JWT, 40-hex) | something key-shaped | **indicative** — may be a key you no longer have, may be a hash |

The exact layer is the one that decides rotation. A prefix hit on its own means
"look closer", not "rotate now": the 40-hex shape is also a git hash, which is
why the tool labels those `deepgram-hex?` and refuses to treat them as proof.

## 3. The decision table

Run:

```powershell
python tools/scrub_logs.py --list
```

| What you see | Rotate? | Why |
|---|---|---|
| `credential: GROQ_API_KEY=n` in `buggu_debug.log.1` or `.2` | **Yes, immediately** | The real key was written. If that file ever synced, the key is public. |
| `credential: DEEPGRAM_API_KEY=n` | **Yes, immediately** | Same. Deepgram also bills per request. |
| `credential: GEMINI_API_KEY=n` | **Yes, immediately** | Same. Note Gemini keys are often reused across projects. |
| `prefix: groq=1` but **no** `credential:` line | **Probably** | A `gsk_` value that is not in the store is either a rotated key you forgot about or a test fixture. Check with `git grep gsk_` first. |
| `prefix: deepgram-hex?=1` only | **Investigate** | 40 hex chars is a git hash as often as a key. Look at the line; if it appears next to "hash"/"commit", ignore it. |
| `phone=…` only | No key rotation | A phone number is PII, not a credential. Delete the file. |
| `non-wake-speech=…` only | No key rotation | That is your own conversation. Deleting is the privacy-correct choice; it is not an incident. |

**Rule of thumb: `credential:` anywhere in the file → rotate that key. Prefix
hit alone → check before acting.**

## 4. Rotation order (do the cheapest-blast-radius first)

If more than one key is affected, rotate in this order:

1. **DEEPGRAM_API_KEY** — pay-per-use, no free tier cushion; a leaked key can
   burn credit overnight.
2. **GROQ_API_KEY** — same reason, and it is the key the app uses most.
3. **GEMINI_API_KEY** — check whether it is used by anything else before you
   revoke it, then rotate.
4. **OPENROUTER / CEREBRAS** — only if they appear.
5. **BUGGU_EXT_TOKEN** — the browser-extension token. Rotate it last because it
   lives only on this machine, but rotate it if it appears: it grants the
   extension bridge access to the app.

If a **Spotify** token appears, revoke the app's access in the Spotify developer
dashboard rather than rotating the secret — the tokens are short-lived, but the
client secret is not.

## 5. How to rotate, given how this project stores keys

Keys live in **Windows Credential Manager** under service `BugguAI`, not in
`.env` (see `docs/PHASE_7_REPORT.md`). So rotating is:

```powershell
# 1. revoke/regenerate in the provider dashboard (browser)
# 2. store the new value — do NOT paste it into a file or into a terminal history
python -c "import keyring,sys; keyring.set_password('BugguAI','GROQ_API_KEY', sys.stdin.read().strip())"

# 3. confirm it resolves and the app starts
python main.py --selftest
```

Step 2 reads from stdin so the key never lands in PowerShell history or in a
process argument. Type it at the prompt and press Ctrl+Z then Enter (Windows) —
or, more simply, use `tools/migrate_env_to_keyring.py` after putting it in a
`.env` you delete immediately. Both are documented in `docs/PHASE_7_REPORT.md`;
the stdin form is the one that leaves no trace.

## 6. After rotating: delete, do not just mask

`tools/scrub_logs.py --rewrite` masks in place and keeps a `.bak`, because
masking can destroy debugging value and you should be able to undo it.

**But the `.bak` still contains the original bytes.** For a file that held a
real key, masking is not enough:

1. Confirm what was there: `python tools/scrub_logs.py --list`
2. Delete the affected files **and their `.bak` copies** — after rotation, the
   log has no further value.
3. Delete the OneDrive version history for that folder if you can: OneDrive web
   → the folder → Version history. A local delete does not remove the uploaded
   copy.
4. Re-run `python tools/scrub_logs.py` and confirm `0` files with key material.

## 7. Prevent the next one

The redaction filter in `buggu/events.py` now masks these prefixes on every log
record, and `python main.py --selftest` runs layer 11 ("Log Secrets") over the
current log every time. A key should never reach disk again. If layer 11 fails,
the filter has a gap — treat it as a bug, not as an accident.

Retention is the backstop: `python main.py --housekeep` (dry run) and
`python main.py --housekeep --apply` delete Buggu's own logs older than
7 days, inside the data directory only. Configure with
`BUGGU_LOG_RETENTION_DAYS` if 7 is too aggressive.

## 8. What this document does not claim

- It does not claim your keys are safe. It tells you how to find out.
- It does not claim OneDrive history is gone after a local delete. Microsoft
  controls that copy; the only real fix is rotation.
- The scrubber only sees files it can read in `logs/`. A key pasted into a
  screenshot, a chat, or `git` history is outside its reach. If a key was ever in
  a committed file, rotate it — `git` history survives a delete.
