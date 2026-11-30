# Sync
`python3 sync.py` updates a project to Atom's latest `main` (or a pinned version), or starts a project in an empty Git folder. Run it from the Git root with your installed Python, outside the venv (Windows: `py sync.py` from a new PowerShell window), after committing, with the app stopped; restart the app after.

```bash
python3 sync.py                              # update files, rebuild venv/, list newer # extend packages
python3 sync.py --no-outdated                # same, without the PyPI lookup
python3 sync.py --no-venv                    # files only (Docker, a venv managed elsewhere)
python3 sync.py --no-venv --no-outdated      # CI
python3 sync.py --status                     # this project's Atom version and the latest; changes no files
python3 sync.py --ref v34.0.0                # that version (a tag vX.Y.Z or a commit on main) instead of the latest
```

## What it changes
- It fetches Atom, hands over to that version's own `sync.py` (in the same run), then applies it. Files are validated before any is written; a write failure rolls back from memory and exits nonzero. A lock (`.atom-sync/lock`) stops overlapping runs; `.atom-sync/state.json` records the synced revision.
- Atom's folders (`docs/`, `router/`, `function/`, `script/`, `static/`, `files/`) mirror Atom exactly: every other file in them is deleted, edited ones included. Root files in `SYNC_FILES` (`config.py`, `main.py`, `AGENTS.md`, `README.md`, `Dockerfile`, `ruff.toml`, `.gitignore`, ...) are replaced; they have no `_extend` version, so a project needing its own Dockerfile or root files is outside the sync model.
- A file Atom renamed is moved with `git mv` when Git tracks it (the only change to the Git index); everything else is written to the working tree.
- Never overwritten: every `*_extend/` folder, `config_extend.py`, `.env`. Each is created when missing: `*_extend/` folders with a short `readme.md`, `tests_extend/__init__.py`, a starter `config_extend.py` (`# base`, `# atom`, `# extend`), a commented `.env`.
- `.gitignore`: everything above `# extend` becomes Atom's (deny-all plus Atom's paths); the project's lines under `# extend` stay (to commit `infra/`, add `!infra/` and `!infra/**`).
- `requirements.txt`: `# atom` becomes exactly Atom's list (a package Atom dropped leaves too; a project still importing it adds it to `# extend`). `# extend` keeps the project's pins (`==`) and option lines, sorted, comments dropped; a package Atom also lists, or a repeat, is removed. Every change and every unpinned line is printed; newer `# extend` versions on PyPI are listed, never installed.
- `venv/` is rebuilt from scratch to match `requirements.txt` exactly, on the Python the `Dockerfile` names (`FROM python:3.14-slim` → `python3.14`), whenever that version, the requirements or the installed packages changed; otherwise it is left alone. The old venv is kept as `venv_old/` until the new one installs. If the venv is in use (the app, `uvicorn --reload`, VS Code's Python extension on Windows), the files still update and sync says what to close. A project inside OneDrive or Dropbox gets files only. When the `Dockerfile` moves to a new Python, install it first.

## Versions
`ATOM_VERSION` in `sync.py`, semver: major when projects must change code (its `CHANGELOG.md` entry has **Upgrade** steps), minor for features, patch for fixes. It is printed by sync (`Atom 33.0.1 -> 34.0.0`, `Already on Atom 34.0.0`), at app startup, and by `/info` (`atom_version`). Each version is a tag `vX.Y.Z` and a GitHub Release, created by CI from the `CHANGELOG.md` entry once the tests pass. `--ref` takes a tag or a commit id on `main`; anything else is refused before a file changes.

## When a sync fails
Rollback works only while the updater runs. If it was killed, restore files from Git (uncommitted changes have no copy), and remove `.atom-sync/lock` only once no updater is running. If the new `sync.py` installed but the rest failed, run sync again.
