"""Exercise the test selector in a disposable checkout with a failing pytest."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import check_tests

FULL = "full pytest --cov=ownmail -q -n auto --dist loadfile"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith(("GIT_", "PRE_COMMIT_", "SSH_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.chdir(tmp_path)

    def git(*args):
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", *args], check=True)

    git("init", "-q")
    Path("tests").mkdir()
    Path("tests/test_case.py").write_text("def test_case(): pass\n")
    Path("SECURITY.md").write_text("Example\n")
    git("add", "SECURITY.md", "tests/test_case.py")
    git("commit", "-qm", "initial")
    return git


def preview(*args):
    return subprocess.check_output([sys.executable, check_tests.__file__, "--dry-run", *args], text=True).strip()


def test_push_uses_committed_range_and_requires_coverage_without_base(repo, monkeypatch):
    Path("SECURITY.md").write_text("Updated\n")
    repo("commit", "-qam", "docs")
    assert preview("--hook") == FULL
    monkeypatch.setenv("PRE_COMMIT_FROM_REF", "HEAD~")
    monkeypatch.setenv("PRE_COMMIT_TO_REF", "HEAD")
    assert preview("--hook") == "no test changes"
    monkeypatch.setenv("PRE_COMMIT_REMOTE_BRANCH", "refs/tags/v1")
    assert preview("--hook") == FULL
    assert preview("--since", "missing").endswith(FULL)


def test_local_layers_cannot_cancel_committed_change(repo):
    test = Path("tests/test_case.py")
    original = test.read_text()
    test.write_text("def test_new(): pass\n")
    repo("commit", "-qam", "tests")
    assert preview("--since", "HEAD~") == "focused pytest -q -n 3 --dist loadfile tests/test_case.py"
    test.write_text(original)
    repo("add", str(test))
    test.write_text("def test_new(): pass\n")
    Path("tests/test_more.py").touch()
    assert preview().endswith("tests/test_case.py tests/test_more.py")
    Path("tests/test_more.py").unlink()
    repo("restore", "--staged", str(test))
    test.write_text(original)
    assert preview().endswith("tests/test_case.py")
    test.unlink()
    assert preview() == FULL


def test_imported_test_helper_needs_full_suite(repo):
    Path("tests/test_case.py").write_text("def helper(): pass\n")
    Path("tests/test_consumer.py").write_text("from tests.test_case import helper\n")
    assert preview() == FULL


def test_impact_includes_smoke_and_changed_tests(repo):
    Path("ownmail").mkdir()
    Path("ownmail/spelling.py").touch()
    Path("tests/test_extra.py").touch()
    assert preview().split() == [
        "impact",
        "pytest",
        "-q",
        "-n",
        "3",
        "--dist",
        "loadfile",
        "tests/test_config.py",
        "tests/test_exact_quotes.py",
        "tests/test_extra.py",
        "tests/test_joined_words.py",
        "tests/test_parser.py",
        "tests/test_search_recall.py",
        "tests/test_search_text.py",
        "tests/test_spelling.py",
    ]
    Path("ownmail/database.py").touch()
    assert preview() == FULL


def test_readme_change_selects_the_test_of_its_examples(repo):
    Path("README.md").touch()
    assert "tests/test_database.py" in preview().split()


def test_broad_change_needs_coverage(repo):
    for index in range(6):
        Path(f"tests/test_{index}.py").touch()
    assert preview() == FULL


def test_rename_to_documentation_includes_deleted_path(repo):
    repo("mv", "tests/test_case.py", "case.md")
    repo("commit", "-qm", "rename")
    assert preview("--since", "HEAD~") == FULL


def test_impact_map_uses_existing_files():
    root = Path(__file__).parents[1]
    for source, tests in check_tests.IMPACT.items():
        assert (root / source).is_file()
        for name in tests.split():
            assert (root / "tests" / f"test_{name}.py").is_file()


@pytest.mark.skipif(os.name != "posix", reason="shell stub")
def test_smoke_propagates_failure(repo, monkeypatch):
    stub = Path("pytest")
    stub.write_text("#!/bin/sh\nexit 7\n")
    stub.chmod(0o700)
    monkeypatch.setenv("PATH", str(Path.cwd()))
    run = subprocess.run([sys.executable, check_tests.__file__, "--smoke"], capture_output=True, text=True)
    assert run.returncode == 7
    assert run.stdout.strip() == "smoke pytest -q -n 3 --dist loadfile tests/test_config.py tests/test_parser.py"
