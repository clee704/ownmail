---
id: TASK-268
title: >-
  Raise dependency floors, lock Python packages by hash, pin actions and hooks
  to commits, and guard publishing
status: In Progress
assignee: []
created_date: '2027-01-01 17:48'
updated_date: '2027-01-02 05:01'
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
- [x] #1 Each floor in `pyproject.toml` is at or above the first release without the advisories checked for this task, and Werkzeug and Jinja2 have floors
- [ ] #2 A lock file with hashes exists for the Python packages, and CI installs from it
- [x] #3 Every action and every hook `rev` is pinned to a full commit hash
- [x] #4 `scripts/publish.sh` stops before the build when `ownmail/` holds an untracked file, and shows the contents of the built archives before the upload
- [x] #5 Dependabot alerts are on for the repository, and a Dependabot configuration keeps the pinned actions current
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Floors were checked against the OSV database (PyPI) on 2027-01-01. The last advisory that sets each floor:

- cryptography >=50.0.0: CVE-2026-69247 / GHSA-g6cj-pr64-35w5, fixed in 50.0.0. Before it: CVE-2026-69248 and CVE-2026-69249 (49.0.0), GHSA-537c-gmf6-5ccf (48.0.1).
- flask >=3.1.3: CVE-2026-27205 / GHSA-68rp-wp8r-4726, fixed in 3.1.3.
- lxml >=6.1.0: CVE-2026-41066 / GHSA-vfmq-68hx-4jfw, fixed in 6.1.0.
- pytest >=9.0.3 (development only): CVE-2025-71176 / GHSA-6w46-j5rx-g56g, fixed in 9.0.3.
- Floors already high enough: mcp 2.3 (last fix 2.2.0, for example GHSA-w4fh-qvv9-3v23), starlette 1.3.1 (GHSA-82w8-qh3p-5jfq, 1.3.1), pypdf 7.4.2 (GHSA-vxwm-8m4v-3m2w, 7.2.0), waitress 3.0.2 (GHSA-3f84-rpwh-47g6, 3.0.1), keyring 24.0.0 (GHSA-8867-vpm3-g98g, 0.10.1).
- No advisories: google-auth, google-auth-oauthlib, google-api-python-client, ruamel.yaml, markupsafe, webauthn, and the other development packages.

The new floor versions install together on Python 3.10, 3.11 and 3.12.

The maintainer approved the two remaining parts on 2027-01-01:

- werkzeug >=3.1.9: CVE-2026-102598 / GHSA-g6x2-hccm-hh4m, fixed in 3.1.9.
- jinja2 >=3.1.6: CVE-2025-27516 / GHSA-cpwx-vrp4-4pq7, fixed in 3.1.6.
- Both were already installed through Flask, and no locked version changed. ownmail does not import them, so deptry ignores DEP002 for these two names.
- Dependabot alerts are on for the repository; the GitHub API confirms it.

Decisions and caveats:
- The lock file is requirements-dev.txt, written by uv and installed by pip. hatchling and editables joined the dev extra so that CI can build ownmail without fetching an unpinned build backend. CI no longer upgrades pip.
- filelock 4.1.0, used through pre-commit only on Python 3.10, has open advisories about other local users of the same machine. The fixed release needs Python 3.11. All other locked versions have no advisory in OSV.
- The deptry hook URL moved to osprey-oss/deptry, where the project now lives; the old URL redirects there.
- publish.sh asks for confirmation after it lists the archives, before it signs, tags or uploads. Checked in a temporary clone with stubs for gpg and twine, stopping at the question.
- The changed workflows passed a schema check and actionlint. They have not run on GitHub.

Criterion 2 stays open until the first CI run passes. So far the lock file installs with pip on macOS for all three Python versions, and uv resolves it for Linux from wheels alone.
<!-- SECTION:NOTES:END -->
