# Moving Buggu out of OneDrive

The project currently lives inside a OneDrive-synced folder. That works, but it
has three costs:

1. **Sync churn** — every `.pyc`, log line and git object is uploaded.
2. **File locks** — OneDrive occasionally holds a handle during write, which
   shows up as `index.lock` errors or "file in use" when running tests.
3. **Path sensitivity** — anything that assumes a stable absolute path can break
   when OneDrive aliases a folder (e.g. `OneDrive - Personal`).

Moving to `C:\dev\buggu` removes all three. The project has no absolute-path
dependencies left (see the change list below), so the move is a copy, not a
migration.

**Target:** `C:\dev\buggu`

---

## 1. Close everything

Quit Buggu, close every terminal that has the project as its current directory,
and exit the editor if it holds the folder. OneDrive cannot copy a locked file.

## 2. Copy the project *without* the venv, data and models

A virtual environment contains absolute paths; the model weights are 39 MB of
downloaded files. Both are reproducible, so neither should be copied.

```powershell
$src = 'C:\Users\adity\OneDrive\Desktop\buggu'
$dst = 'C:\dev\buggu'

New-Item -ItemType Directory -Force -Path $dst | Out-Null

robocopy $src $dst /E /XD venv .git __pycache__ .pytest_cache logs data /XF *.pyc /NFL /NDL /NJH /NJS
```

`/XD … data` skips the whole data directory; step 5 restores the parts you need.
If you would rather keep the encrypted memory database and the enrolled
voiceprint, copy `data` too and **skip** the `/XD data` exclusion — but copy it
after Buggu has been closed, or OneDrive will hand you a half-synced file.

## 3. Bring the git repository along

The repository is what makes the copy reproducible, so copy it — not the stale
OneDrive-locked one:

```powershell
robocopy "$src\.git" "$dst\.git" /E /NFL /NDL /NJH /NJS
```

Then confirm the new copy still points at its own root:

```powershell
cd C:\dev\buggu
git rev-parse --show-toplevel     # must print C:/dev/buggu
git status                        # must be clean
```

If `--show-toplevel` prints the OneDrive path, you copied a `.git` that is still
a worktree entry; run `git init` inside `C:\dev\buggu` instead and commit the
snapshot (see `docs/GIT_CLEANUP.md`).

## 4. Recreate the virtual environment

```powershell
cd C:\dev\buggu
powershell -ExecutionPolicy Bypass -File scripts\setup_venv.ps1
```

That script creates `venv\`, upgrades pip, installs `requirements.txt` and
`requirements-dev.txt`, sets `PYTHONPATH` for the session, and prints the
verification commands. Add `-Dev` to skip the runtime install if you only want
the tooling.

## 5. Restore models and data

```powershell
cd C:\dev\buggu
python tools\fetch_models.py          # downloads + SHA-256 verifies all six files
```

Then, only if you want your existing history, copy these across from the old
folder:

| Path | Contents |
|---|---|
| `data\buggu_memory.db` | contacts, notes, study sessions (encrypted) |
| `data\*.dpapi` | DPAPI-wrapped DB key — **machine + user bound** |
| `data\user_voiceprint.*` | enrolled speaker embedding |
| `.env` | non-secret local settings (keys live in Credential Manager) |

The `.dpapi` blobs decrypt only for the same Windows user on the same machine,
so a machine move requires re-enrolling the speaker and re-saving the DB key.
That is by design, not a bug.

## 6. Verify

```powershell
cd C:\dev\buggu
$env:PYTHONPATH = (Get-Location).Path
venv\Scripts\python.exe main.py --selftest
venv\Scripts\python.exe tools\fetch_models.py --check
venv\Scripts\python.exe -m pytest -q
```

Expected: the self-test prints PASS on layers 1–10 (layers 3 and 8 need a mic
and speakers), `--check` prints "All models … verified", and pytest is green.
Layer 5 says "offline Whisper 'base.en'" when the wake model is in place, or
"no local engine: orb click / hotkey only" if it is not.

## 7. Only then remove the old copy

```powershell
Remove-Item -LiteralPath 'C:\Users\adity\OneDrive\Desktop\buggu' -Recurse -Force
```

Do this last, and only after step 6 passes in the new location. To be extra
safe, rename instead of delete:

```powershell
Rename-Item 'C:\Users\adity\OneDrive\Desktop\buggu' 'buggu-old'
```

and delete `buggu-old` a week later once you are sure nothing is missing.

---

## What changed so the project is movable

Every absolute developer path that used to exist was replaced. Nothing else in
the behaviour changed.

| File | Before | After |
|---|---|---|
| `Start_Buggu.bat` | `cd /d "C:\Users\adity\.gemini\antigravity\scratch\buggu"` | `cd /d "%~dp0"` + venv existence check + `PYTHONPATH=%~dp0` |
| `tools\measure_router_recall.py` | `sys.path.insert(0, r"C:\Users\adity\OneDrive\Desktop\buggu")` | `Path(__file__).resolve().parent.parent` |
| `buggu\config.py` (`ALLOWED_FILE_ROOTS`) | literal `C:\Users\adity\.gemini\antigravity\scratch` | `Path.home() / ".gemini" / "antigravity" / "scratch"` |
| `tests\test_whatsapp_and_risk.py` | dummy file under `C:\Users\adity\...\buggu\data` | `tempfile.TemporaryDirectory()` |
| `tests\test_phase8_release_checks.py` | comment/docstring contained the literal path | pattern assembled from pieces so the file does not contain it |

The other 20+ tools already used `Path(__file__).resolve().parent.parent`; they
were verified, not changed. A repository-wide grep for
`[A-Za-z]:\\?Users\\?<name>\\` now returns nothing in source.

## Why not just delete OneDrive?

Buggu itself has no opinion about OneDrive. The reason to move is the three
costs at the top — sync churn, transient locks during test runs, and the fact
that a syncing folder is a poor place to keep a git repository that you push
from. `C:\dev\buggu` is a plain local folder with none of that.
