---
id: TASK-268
title: >-
  Raise dependency floors, lock Python packages by hash, pin actions and hooks
  to commits, and guard publishing
status: To Do
assignee: []
created_date: '2027-01-01 17:48'
labels:
  - security
  - chore
dependencies: []
priority: low
type: chore
ordinal: 236000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the security audit of 2027-01-01 (storage S9, S10, S11).

- Floors in `pyproject.toml` admit releases with known flaws, for example `flask>=2.0.0` and `cryptography>=38.0.3`. Werkzeug and Jinja2 have no floor of their own. A fresh install takes current versions, so this matters for an environment that already holds old ones. The reviewer named the advisories from memory; check them against a database.
- No lock file with hashes exists for the Python packages, so CI and each install take the newest releases.
- Actions are pinned to tags (`.github/workflows/ci.yml`, `.github/workflows/commits.yml`), and so are the hooks in `.pre-commit-config.yaml`. A moved tag in a hook repository runs code on the machine of the maintainer at the next hook install.
- `scripts/publish.sh` checks `git diff`, which sees tracked files only. An untracked file under `ownmail/` that `.gitignore` does not name would be built into the wheel and the sdist (suspected; no build was run). An upload cannot be undone.
- Dependabot alerts would report a flawed pinned version. The repository has no Dependabot configuration.

Changing `publish.sh` is fine without publishing; a release itself still needs sign-off from the maintainer.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each floor in `pyproject.toml` is at or above the first release without the advisories checked for this task, and Werkzeug and Jinja2 have floors
- [ ] #2 A lock file with hashes exists for the Python packages, and CI installs from it
- [ ] #3 Every action and every hook `rev` is pinned to a full commit hash
- [ ] #4 `scripts/publish.sh` stops before the build when `ownmail/` holds an untracked file, and shows the contents of the built archives before the upload
- [ ] #5 Dependabot alerts are on for the repository, and a Dependabot configuration keeps the pinned actions current
<!-- AC:END -->
