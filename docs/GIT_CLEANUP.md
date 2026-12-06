# Git cleanup — removing the stray `C:\.git` repository

The machine had a git repository rooted at `C:\` with zero commits. Windows
created it above the project, so `git rev-parse --show-toplevel` from the project
directory used to answer `C:/`, and `git status` walked the entire user profile
(emitting `Permission denied` for `$Recycle.Bin`, `System Volume Information`,
`Recovery`, …).

That repository is harmless but it is the wrong root, and every git command run
inside the project had to fight it. The project now has **its own** repository at
`C:\Users\adity\OneDrive\Desktop\buggu\.git`.

**This document does not delete `C:\.git`.** Deleting a `.git` directory is
irreversible, so it stays a deliberate action you take after verifying the facts
below. Nothing in the project depends on it.

---

## 1. Verify the old repository is empty

Run these and compare. If `rev-list --count` errors and `log` shows nothing,
there is nothing to lose.

```powershell
git -C C:\ rev-list --count --all
```

Expected (the reason this is safe):

```
fatal: bad revision 'HEAD'
```

or `0` if a ref exists but points nowhere. Then:

```powershell
git -C C:\ log --all --oneline
git -C C:\ stash list
git -C C:\ branch -a
```

Expected: **no output** for all three. Any commit, stash or branch here means
stop and inspect it before deleting anything.

## 2. Verify the old repository never tracked the project

If it had committed your files, deleting it would not lose them from disk — the
working tree is untouched — but it would lose history. Confirm there is no
history to lose:

```powershell
git -C C:\ ls-files | Select-String "Users/adity"
```

Expected: no output.

## 3. Verify the new repository is correct and independent

```powershell
cd C:\Users\adity\OneDrive\Desktop\buggu
git rev-parse --show-toplevel
```

Expected — this is the acceptance check for step 1 of the hygiene work:

```
C:/Users/adity/OneDrive/Desktop/buggu
```

```powershell
git log --oneline
git status
```

Expected:

```
06d8a67 baseline after 11 phases (0-10)
On branch main
nothing to commit, working tree clean
```

If `git status` prints no `Permission denied` / `could not open` warnings, the
project is no longer walking `C:\` and the old repo is already being ignored.

## 4. Confirm the new repo does not point at the old one

```powershell
cd C:\Users\adity\OneDrive\Desktop\buggu
git rev-parse --git-dir
```

Expected: `.git` (a relative path inside the project). If it prints an absolute
path such as `C:/.git`, the project is still using the old repository and you
must not delete anything — run `git init` again inside the project directory.

## 5. Delete the old repository (only after 1–4 pass)

Close every terminal, editor and file explorer window that is sitting in `C:\`,
then in an **Administrator** PowerShell:

```powershell
Remove-Item -LiteralPath 'C:\.git' -Recurse -Force
```

If it refuses with an access error, something still holds a handle. Find it with:

```powershell
Get-Process | Where-Object { $_.Path -like 'C:\*' } | Select-Object Id, ProcessName, Path
```

and close the offender (usually an editor with a git integration, or a terminal
whose current directory is `C:\`).

## 6. Verify the deletion

```powershell
Test-Path C:\.git          # expected: False
git -C C:\ status          # expected: fatal: not a git repository
cd C:\Users\adity\OneDrive\Desktop\buggu
git status                 # expected: clean, and noticeably faster
git log --oneline          # expected: the baseline commit still there
```

The last line is the important one: the project repository is independent, so
removing `C:\.git` cannot affect it.

---

## Why the project repository is a single commit

The eleven phase reports (`docs/PHASE_0_REPORT.md` … `docs/PHASE_10_REPORT.md`)
describe work that was done before any repository existed at the project root.
There is no per-phase file history to reconstruct — the files on disk only ever
held their final state — so inventing eleven commits would mean fabricating
diffs that never happened.

What exists instead:

| Commit | Contents |
|---|---|
| `06d8a67` baseline after 11 phases (0-10) | 143 source files, no models, no data, no secrets |

Future work gets real, small commits. If you want phase-level history anyway, the
honest way is to tag from here going forward, not to split a single snapshot into
eleven fictional ones.

## Notes specific to OneDrive

The project sits inside a OneDrive-synced folder, which has two practical effects:

1. `.git` is synced too. OneDrive sometimes locks files mid-write, which shows up
   as transient `index.lock` errors. If that happens, close the app and retry; do
   not delete the lock while a git process is running.
2. Sync churn costs bandwidth on every commit, because `.git/objects` changes.
   `docs/MIGRATION.md` covers moving the project out of OneDrive entirely, which
   removes both problems.
