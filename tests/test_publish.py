"""Tests for the checks that stop a release before it builds."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.name != "posix", reason="The release script needs a POSIX shell")

SCRIPT = Path(__file__).parent.parent / "scripts" / "publish.sh"


@pytest.fixture
def publish(tmp_path, monkeypatch):
    """Return a dry run in a disposable repository that stops at the GPG key check."""
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gpg = bin_dir / "gpg"
    gpg.write_text("#!/bin/sh\n")
    gpg.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "ownmail").mkdir()
    shutil.copy(SCRIPT, repo / "scripts")
    (repo / "pyproject.toml").write_text('version = "1.0.0-dev"\n')
    (repo / "ownmail" / "__init__.py").write_text("")
    (repo / ".gitignore").write_text("*.tmp\n")

    def git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-q", "-m", "chore: start")

    def run():
        result = subprocess.run(
            ["bash", "scripts/publish.sh", "patch", "--dry-run"],
            cwd=repo,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )
        assert result.returncode == 1
        return result.stdout

    return repo, run


@pytest.mark.parametrize("excluded_locally", [False, True])
def test_untracked_package_file_stops_the_release(publish, excluded_locally):
    repo, run = publish
    (repo / "ownmail" / "notes.txt").write_text("private\n")
    if excluded_locally:
        (repo / ".git" / "info" / "exclude").write_text("notes.txt\n")

    output = run()

    assert "ownmail/notes.txt" in output
    assert "No GPG secret key found" not in output


def test_a_file_ignored_only_in_another_case_stops_the_release(publish):
    repo, run = publish
    subprocess.run(["git", "config", "core.ignorecase", "true"], cwd=repo, check=True)
    (repo / "ownmail" / "NOTES.TMP").write_text("private\n")

    assert "ownmail/NOTES.TMP" in run()


def test_files_that_the_build_skips_do_not_stop_the_release(publish):
    repo, run = publish
    (repo / "ownmail" / "cache.tmp").write_text("")
    (repo / "notes.txt").write_text("outside the package\n")

    assert "No GPG secret key found" in run()
