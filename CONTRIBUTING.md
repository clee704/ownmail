# Contributing to ownmail

Thanks for your interest in contributing to ownmail!

This is the rulebook for **everyone working in this repo, human and AI alike** —
commit and branch conventions, dev setup, testing, and database migrations.

> **AI agents:** read [AGENTS.md](AGENTS.md) as well. It covers the rules that
> apply only to you (autonomy, session start, the backlog ledger, the
> STOP-and-ask list) and does not repeat what's here.

## Development Setup

```bash
# Clone the repo
git clone https://github.com/clee704/ownmail.git
cd ownmail

# Create a virtual environment
python3 -m venv venv
source venv/bin/activate

# Install in development mode
pip install -e ".[dev,mcp,pdf-search,sign-in]"

# Install the web interface's HTML sanitizer dependencies (needs Node.js with npm)
ownmail setup --web

# Install commit and message checks, and test selection at push time
pre-commit install
```

### Pinned dependencies

CI installs the Python packages from `requirements-dev.txt`, which pins every
version by hash for Python 3.10 to 3.12. To use the same versions locally,
replace the `pip install` line above with:

```bash
pip install --require-hashes -r requirements-dev.txt
pip install --no-deps --no-build-isolation -e .
```

After changing a dependency in `pyproject.toml`, update the file with
[uv](https://docs.astral.sh/uv/) and commit both:

```bash
uv pip compile pyproject.toml --universal --python-version 3.10 --generate-hashes \
  --extra dev --extra mcp --extra pdf-search --extra sign-in \
  --no-emit-index-url -o requirements-dev.txt
```

uv keeps the versions already in the file when they still fit. Add `--upgrade`
to move all packages to their newest versions, or `--upgrade-package <name>`
for one.

GitHub Actions and pre-commit hooks are pinned to commit hashes, with the
version in a comment. Dependabot opens pull requests for the actions. Update the
hooks with `pre-commit autoupdate --freeze`, and keep the Ruff hook and the
`ruff` pin in `pyproject.toml` at the same version.

## Fast feedback and shared test runners

Run a specific file while editing, or use the selector from the repository root
with the development environment active.

```bash
python scripts/check_tests.py --smoke       # parser and configuration
python scripts/check_tests.py               # staged, unstaged and nonignored untracked files
python scripts/check_tests.py --since HEAD~ # also include the last commit
python scripts/check_tests.py --full        # all tests with coverage
```

Add `--dry-run` to preview the command. The hook checks the range supplied by
pre-commit and includes differences from its tip to the index, unstaged edits
visible to the hook and nonignored untracked files. Tests run in the current
checkout, even when the range ends at an older commit. After committing, set
`BASE` to the starting commit of the task to run the same checks without pushing.

```bash
pre-commit run --hook-stage pre-push --from-ref "$BASE" --to-ref HEAD
```

| Change | Local pytest selection |
|---|---|
| Only `backlog/`, `docs/` or root Markdown except `README.md` | None |
| `README.md` | Smoke tests and the test of its search examples |
| Up to five standalone test modules | Edited tests |
| Up to two [mapped source files](scripts/check_tests.py) plus up to five standalone test modules | Smoke tests, related suites and edited tests |
| Everything else, including shared helpers, removed modules, fixtures, dependencies and missing push ranges | Full suite with coverage |

Keep the map current when adding tests. Push the checked-out branch with a
clean tree so tests run against the commit being pushed. A new branch can
have a range if pre-commit finds a common base. A first push without a base
runs full coverage. Before a release or if unsure of the impact, run
`pre-commit run -a --hook-stage pre-push`. CI always runs the full matrix.

By default pytest uses this checkout. To delegate full runs to a trusted
executable, set `git config --local ownmail.testRunner /absolute/path/to/runner`.
This setting applies across Git worktrees. The runner receives the original
arguments for bare `pytest`, `pytest -q`, `pytest --cov=ownmail` and the push
hook's full pytest command. It must run the entire suite, preserve the configured
coverage gate when requested and return a failing status on any failure.
It inherits `OWNMAIL_TEST_PYTHON` and `OWNMAIL_TEST_RUNNER_ACTIVE=1` so it can
call pytest without recursion. Use only synthetic inputs on remote workers.
Focused tests bypass this setting. Disable delegation
with `git config --local --unset ownmail.testRunner`.

## Running Locally

```bash
# Run directly
python3 -m ownmail --help

# Or after pip install -e .
ownmail --help
```

When developing the web interface, run:

```bash
ownmail serve --reload
```

Python source edits restart the server, and template edits appear on the next
page refresh. This leaves the interactive debugger disabled. `--debug` enables
both reloading and the debugger and is restricted to localhost. `--reload` with a
non-localhost `--host` prints a warning but still starts. Add `--no-browser` to
suppress the initial browser tab.

## Code Style

- Python 3.10+ (see `requires-python` in `pyproject.toml`)
- Follow PEP 8, enforced by ruff
- Use type hints where practical
- Keep functions focused and small
- Add docstrings for public methods

### File Formatting

- No trailing whitespace
- Files must end with a newline (Linux style)
- Use LF line endings only, no CRLF (Linux style)

## Testing

```bash
pytest
```

Message contrast tests use a real browser. Install their development dependency
and browser once:

```bash
npm --prefix ownmail/sanitizer ci --ignore-scripts --include=dev
npm --prefix ownmail/sanitizer exec -- playwright install chromium
OWNMAIL_REQUIRE_BROWSER_TESTS=1 pytest tests/test_email_contrast.py
```

These tests skip when Playwright or its browser is unavailable locally. CI
requires them on Python 3.12. Set `OWNMAIL_BROWSER_ENGINE=webkit` to check WebKit
after installing it with `playwright install webkit`.

Tests and `ownmail serve` never run npm. Until the sanitizer dependencies are
installed, the sanitizer integration tests skip and `ownmail serve` refuses to
start. When `package-lock.json` changes, run `ownmail setup --web` again; it
installs Playwright too if it was installed. To change a version, edit
`package.json`, run
`npm --prefix ownmail/sanitizer install --package-lock-only --ignore-scripts`,
and commit both files.

### Code Coverage

We enforce a coverage barrier to prevent regressions. Run tests with coverage:

```bash
pytest --cov=ownmail --cov-report=term-missing
```

Current minimum coverage: **95%**, including branches (configured in `pyproject.toml`).

When adding new code, write tests to maintain or improve coverage. The build will fail if coverage drops below the barrier.

## Before Committing

`pre-commit install` wires up these stages, split by how long they take:

| Stage | Checks | Cost |
|---|---|---|
| **on commit** | File hygiene (trailing whitespace, final newline, LF endings), `ruff check --fix`, `ruff format`, `deptry`, [secret and personal data scan](#secret-and-personal-data-checks) of the staged change | ~0.7s |
| **on commit message** | The header follows [Commit Messages](#commit-messages); the same scan of the message | instant |
| **on push** | Hygiene, lint, dependency and outgoing commit scans, plus [selected tests](#fast-feedback-and-shared-test-runners) | Depends on the changes |

The full hook and CI run pytest in parallel with `-n auto --dist loadfile`.
Smaller selections use three workers.

To run the full set by hand, against the whole repo:

```bash
pre-commit run -a --hook-stage pre-push
```

The individual pieces, if you'd rather run them directly:

```bash
ruff check .          # Lint
ruff format .         # Format
pytest --cov=ownmail  # Tests + coverage gate
```

Most lint errors can be auto-fixed with `ruff check . --fix`.

**A clean local run does not guarantee a green build.** ownmail supports Python
3.10–3.12 and you are probably developing on something newer, so CI is testing
versions you aren't. Local hooks are a fast filter; CI is the gate.

> `.eml` files under `tests/fixtures/` are excluded from the formatting hooks —
> they're byte-exact test inputs, several deliberately malformed or truncated.
> Don't "fix" them.

### Secret and personal data checks

This repository is public, and a pushed commit stays public. The hooks and CI
run [Gitleaks](https://github.com/gitleaks/gitleaks) through
`scripts/scan_outgoing.py`. `.gitleaks.toml` adds repository rules to the
default credential rules: home directories, macOS temporary directories, email
addresses, US phone numbers, Korean mobile numbers, US and Korean national ID numbers,
tunnel and tailnet host names, and Google OAuth client IDs.

pre-commit builds the pinned Gitleaks version on first use and downloads Go if
it is missing, which takes a few minutes. To run the script or its tests
directly, install Gitleaks 8.30 or later, for example with
`brew install gitleaks`. Without it, `pytest` skips those tests.

```bash
python scripts/scan_outgoing.py --tree                      # tracked files, as staged
python scripts/scan_outgoing.py --range origin/master..HEAD # commits to push, with messages
python scripts/scan_outgoing.py --range HEAD                # the whole history
```

Each command reads only Git objects and the index, so ignored archives, databases
and `config.yaml` are never opened. A finding shows the file, line, rule and
commit without the matched value.

If a scan fails, remove the value. When it is in an earlier unpushed commit,
rewrite that commit too, because the range scan reads every commit. Treat a
credential that was already pushed as compromised and revoke it.

Use `example.com`, `example.org`, `example.net`, or a `.test`, `.example` or
`.invalid` domain for new fixtures. If a test needs another address, add the
exact value to the fixture allowance in `.gitleaks.toml`, which applies only to
the listed paths. `gitleaks:allow` comments have no effect.

Limits:

- Names, postal addresses, message text, account totals and other free-form
  personal data have no rule. Read your diff.
- Commit author and committer fields, binary files, and the lock files and
  document or image types that Gitleaks excludes by default are not scanned.
- Pull request titles, descriptions and comments are not scanned.
- Hooks run only after `pre-commit install`. CI runs after the push, so it
  reports a leak that is already public.
- A scan of the whole history reports placeholder addresses in old versions of
  files. They were reviewed when this check was added, and none is personal.

## Continuous Integration

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs on every push to
`master` and every PR:

- **lint** — `ruff check`, `ruff format --check`, `deptry`, and the secret and
  personal data scan with its tests (once, on 3.12)
- **test** — the full suite with coverage across Python 3.10, 3.11, and 3.12,
  with Node.js and `ownmail setup --web` so the HTML-sanitizer integration tests
  actually run instead of skipping

Both jobs install from the [lock file](#pinned-dependencies).

The matrix mirrors the versions in `pyproject.toml`'s classifiers. If you change
the supported Python range, update both.

[`.github/workflows/commits.yml`](.github/workflows/commits.yml) checks
Conventional Commit headers: every commit pushed to `master`, and each PR's
title, which becomes the squashed commit header. It re-runs when a PR title is
edited.

## How changes land

Which path applies depends on whether you have write access — the two aren't
alternatives you choose between.

**Outside contributors** — fork the repo, branch, and open a PR. CI must pass
before it's merged. See [Pull Requests](#pull-requests) below.

**Maintainers** — commit to `master` directly. This is a small project with one
maintainer; routing every change through a PR you review and merge yourself
adds a CI wait without adding a reviewer.

Use a PR anyway when the change is one of these:

- Database schema or migrations — anything touching an existing user's `ownmail.db`
- Credential/keychain handling, or the Gmail OAuth flow
- Anything that deletes or moves archived `.eml` files
- Adding a runtime dependency, or changing the supported Python range

That's the same list AGENTS.md flags as STOP-and-ask, for the same reason:
these are the changes that are expensive or impossible to walk back, so they're
worth a green matrix and a deliberate second look before they land.

GitHub enforces the mechanics with two rulesets on `master`:

- **master integrity** blocks force pushes and branch deletion for everyone.
  An authorized history rewrite means disabling it for that push and turning
  it back on afterwards.
- **master merge gate** requires a PR with passing `lint`, `test (3.10)`,
  `test (3.11)`, `test (3.12)`, and `conventional` checks. Repository admins
  bypass it, which is what lets maintainers commit directly.

Squash is the only enabled merge method, and the squashed commit takes the PR
title and body.

### Review

Review scales with how hard a change is to undo:

- **Direct commits** — the author reviews their own diff before committing.
  The local hooks and CI are the check; no second reviewer is needed.
- **PR-route changes** (the list above) — someone other than the author
  reviews the PR before it merges. When an AI agent wrote the change, the
  maintainer's review is that review. When the maintainer wrote it, use a
  reviewer that took no part in writing it, such as a fresh AI review session
  given the diff and the task. Resolve or answer each finding in the PR.
- **Outside contributions** — the maintainer reviews every PR, and CI must pass.

## Branches

Branch off `master`, one branch per change:

```
<type>/<short-desc>
```

`<type>` is the same set as the commit types below; `<short-desc>` is a few
lowercase, hyphenated words.

```
feat/eml-import
fix/fts5-orphan-rows
docs/agents-md
refactor/extract-email-parser
```

## Commit Messages

Use [Conventional Commits](https://www.conventionalcommits.org/) with a clear,
concise description. The commit-message hook and CI enforce the header format
and the type list below. Scopes such as `feat(web):` are not used.

### Format

```
<type>: <description>

[optional body]
```

### Types

| Type | Description |
|------|-------------|
| `feat` | New feature |
| `fix` | Bug fix |
| `docs` | Documentation changes |
| `test` | Adding or updating tests |
| `refactor` | Code refactoring (no functional change) |
| `perf` | Performance improvements |
| `chore` | Maintenance tasks (deps, CI, etc.) |
| `release` | Version bump for a published release |

### Examples

```
feat: add db-check command for database integrity

fix: use NOT IN instead of LEFT JOIN for FTS5 performance

docs: add detailed help messages for all commands

test: add unit tests for EmailParser

refactor: extract email parsing into separate class

perf: batch FTS deletes at end of reindex for 10x speedup
```

### Guidelines

- Use imperative mood: "add feature" not "added feature"
- Keep the first line within 72 characters
- Add body for complex changes explaining why, not just what
- Reference the backlog task ID when there is one: `feat: add import command (TASK-7)`

## Pull Requests

### One PR = one squashed commit

PRs are **squash-merged**. Every PR lands on `master` as exactly one commit, so:

- **The PR title is that commit's Conventional Commits header.** It must follow
  the `<type>: <description>` format above — it's what ends up in the history,
  not your individual work-in-progress commit messages.
- **Keep each PR self-contained and focused on one change.** Don't mix a
  refactor with a feature, or a bug fix with a dependency bump. If a change
  needs two Conventional Commits types to describe it, it's two PRs.

This matters because `master`'s history *is* the changelog: release notes are
generated from the commit headers. One noisy or mistyped PR title puts a wrong
entry in the changelog permanently, and a PR that mixes concerns can't be
described by a single type at all.

The same "one self-contained change per commit" rule applies to commits pushed
straight to `master` — there's just no PR title to get right, since the commit
header *is* the header.

### Checklist

1. Branch off `master` following the naming convention above
2. Make your changes
3. Update documentation if needed
4. Add tests for new functionality
5. The push checks pass; `git push` runs them
6. Open the PR with a Conventional Commits title and a description of *why*

## Database Migrations

When changing the database schema:

### Before v1.0.0 (Pre-release)

For an unreleased schema that no existing archive uses, update the `CREATE TABLE`
statements in `_init_db()`. Schemas already in use need migrations and tests
against existing archives, even before v1.0.0.

### After v1.0.0 (Post-release)

Once published, we must support migration from previous versions:

1. **Adding a column**: Use `ALTER TABLE ... ADD COLUMN` with try/except:
   ```python
   try:
       conn.execute("ALTER TABLE emails ADD COLUMN new_column TEXT")
   except sqlite3.OperationalError:
       pass  # Column already exists
   ```

2. **Renaming a column**: SQLite doesn't support `RENAME COLUMN` in older versions. Create new, copy, drop old.

3. **Changing column type**: Requires table rebuild (create new table, copy data, drop old, rename).

4. **Always test migrations**: Test with a database from the previous release.

### Schema Version Tracking (Future)

For complex migrations, we may add a `schema_version` to `sync_state`:
```python
conn.execute("INSERT OR REPLACE INTO sync_state VALUES ('schema_version', '2')")
```

## Philosophy Reminders

When contributing, keep these principles in mind:

- **Files are the source of truth** — The `.eml` files are the archive. The database is just an index.
- **Fail gracefully** — Handle malformed emails, network errors, etc. without crashing.
- **Resumable operations** — Long-running commands should be safe to Ctrl-C and resume.
- **Minimal dependencies** — Only add dependencies when truly necessary.

## Questions?

Open an issue for discussion before starting major changes.
