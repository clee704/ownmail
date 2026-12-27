"""Tests for the secret and personal data scan. Every value here is invented."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts import scan_outgoing

ROOT = Path(__file__).parents[1]

# Joined at run time so that the scan accepts this file.
HOME = "/Users/" + "jdoe/mail"
ADDRESS = "jane.doe" + "@fastmail.com"
PROHIBITED = [
    pytest.param("github-pat", "ghp_" + "9aF3kLm2QxZ7" + "vB1nR8tY4wE6uC5sD0gHj2Xp", id="token"),
    pytest.param("home-path", HOME, id="macos-home"),
    pytest.param("home-path", "/home/" + "jdoe", id="linux-home"),
    pytest.param("home-path", "C:\\Users\\" + "jdoe", id="windows-home"),
    pytest.param("home-path", '"C:\\\\Users\\\\' + 'jdoe"', id="escaped-windows-home"),
    pytest.param("macos-temp-path", "/var/folders/" + "ab/cdefghijklmnopqrstu0123456789/T", id="macos-temp"),
    pytest.param("email-address", ADDRESS, id="address"),
    pytest.param("email-address", "alice" + "@gmail.com", id="fixture-address-elsewhere"),
    pytest.param("email-address", "jane" + "@example.com.fastmail.com", id="reserved-domain-prefix"),
    pytest.param("phone-number", "(415) " + "867-5309", id="us-phone"),
    pytest.param("phone-number", "010-" + "2345-6789", id="korean-phone"),
    pytest.param("national-id", "123-" + "45-6789", id="ssn"),
    pytest.param("national-id", "900101-" + "1234567", id="korean-rrn"),
    pytest.param("private-host", "laptop.tail1234" + ".ts.net", id="tailnet-host"),
    pytest.param("google-client-id", "123456789012-" + "a1b2" * 8 + ".apps.googleusercontent.com", id="client-id"),
]
PROJECT_ADDRESS = "noreply" + "@anthropic.com"
ATTRIBUTION = f"Co-Authored-By: Claude Opus 5.6 <{PROJECT_ADDRESS}>"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    if not shutil.which("gitleaks"):
        if os.environ.get("OWNMAIL_REQUIRE_GITLEAKS") == "1":
            pytest.fail("Gitleaks is required")
        pytest.skip("Gitleaks is unavailable")
    # A push hook exports GIT_DIR, which would redirect these commands to the real repository.
    for name in [name for name in os.environ if name.startswith(("GIT_", "PRE_COMMIT_"))]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)

    def git(*args):
        return subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.com")
    monkeypatch.chdir(tmp_path)
    return git


def stage(repo, path, text):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(text + "\n")
    repo("add", path)


def commit(repo, message):
    repo("commit", "-q", "--allow-empty", "-m", message)
    return repo("rev-parse", "HEAD")


@pytest.mark.parametrize("rule, value", PROHIBITED)
def test_tree_scan_names_the_location_and_hides_the_value(repo, capfd, rule, value):
    stage(repo, "notes.md", f"First line\nvalue = {value}")

    assert scan_outgoing.main(["--tree"]) == 1
    output = "".join(capfd.readouterr())
    assert f"notes.md:2: {rule}\n" in output
    assert value.strip('"') not in output


@pytest.mark.parametrize(
    "text",
    [
        "reader@example.com, reader@mail.example.org and reader@list.test",
        "/Users/you/mail, /home/user and C:\\Users\\example",
        "(415) 555-0123",
        "@pytest.mark.parametrize, playwright@1.66.1",
        "https://gmail.googleapis.com/gmail/v1/users/me/messages",
    ],
    ids=["addresses", "homes", "phone", "at-signs", "api-path"],
)
def test_tree_scan_accepts_reserved_example_data(repo, text):
    stage(repo, "notes.md", text)

    assert scan_outgoing.main(["--tree"]) == 0


def test_fixture_addresses_are_accepted_only_in_tests(repo, capfd):
    stage(repo, "tests/test_sample.py", "alice" + "@gmail.com")
    assert scan_outgoing.main(["--tree"]) == 0

    stage(repo, "tests/test_sample.py", ADDRESS)
    stage(repo, "docs/tests/sample.md", "alice" + "@gmail.com")
    assert scan_outgoing.main(["--tree"]) == 1
    assert sorted(capfd.readouterr().err.splitlines()[:2]) == [
        "docs/tests/sample.md:1: email-address",
        "tests/test_sample.py:1: email-address",
    ]


def test_project_attribution_is_accepted(repo):
    for name in ("pyproject.toml", "LICENSE"):
        stage(repo, name, (ROOT / name).read_text())
    commit(repo, f"chore: add project files\n\n{ATTRIBUTION}")

    assert scan_outgoing.main(["--range", "HEAD"]) == 0


def test_tree_scan_skips_ignored_and_untracked_files(repo):
    stage(repo, ".gitignore", "archive/")
    Path("archive").mkdir()
    Path("archive/message.eml").write_text(ADDRESS)
    Path("untracked.txt").write_text(ADDRESS)

    assert scan_outgoing.main(["--tree"]) == 0


def test_inline_comments_cannot_silence_a_finding(repo):
    stage(repo, "notes.md", f"{ADDRESS} gitleaks:allow")

    assert scan_outgoing.main(["--tree"]) == 1


def test_staged_scan_covers_only_the_staged_change(repo):
    stage(repo, "old.md", ADDRESS)
    commit(repo, "docs: add notes")
    stage(repo, "new.md", "Nothing private")
    assert scan_outgoing.main(["--staged"]) == 0

    stage(repo, "new.md", HOME)
    assert scan_outgoing.main(["--staged"]) == 1


def test_range_scan_covers_content_removed_before_the_push(repo, capfd):
    base = commit(repo, "docs: start")
    stage(repo, "notes.md", ADDRESS)
    leaked = commit(repo, "docs: add notes")
    repo("rm", "-q", "notes.md")
    clean = commit(repo, "docs: remove notes")

    assert scan_outgoing.main(["--range", f"{base}..{clean}"]) == 1
    assert f"notes.md:1: email-address (commit {leaked[:12]})\n" in capfd.readouterr().err
    assert scan_outgoing.main(["--range", f"{leaked}..{clean}"]) == 0


def test_range_scan_covers_commit_messages(repo, capfd):
    base = commit(repo, "docs: start")
    leaked = commit(repo, f"docs: explain\n\nSeen in {HOME}")

    assert scan_outgoing.main(["--range", f"{base}..{leaked}"]) == 1
    assert f"commit-message/{leaked}:3: home-path\n" in capfd.readouterr().err


def test_range_scan_fails_on_an_unknown_revision(repo):
    commit(repo, "docs: start")

    with pytest.raises(subprocess.CalledProcessError):
        scan_outgoing.main(["--range", "missing..HEAD"])


@pytest.mark.parametrize(
    "line, status",
    [
        (ATTRIBUTION, 0),
        ("Co-authored-by: Helper <12345+Helper" + "@users.noreply.github.com>", 0),
        (f"Co-Authored-By: Jane <{ADDRESS}>", 1),
        (f"Ask {ADDRESS} <{PROJECT_ADDRESS}>", 1),
    ],
    ids=["project", "github", "personal", "outside-trailer"],
)
@pytest.mark.parametrize("ending", ["\n", ""], ids=["newline", "no-newline"])
def test_message_scan_accepts_only_attribution_trailers(repo, line, status, ending):
    Path("message").write_text(f"docs: explain\n\n{line}{ending}")

    assert scan_outgoing.main(["--message", "message"]) == status


def test_push_scans_the_outgoing_range_or_the_tree(repo, monkeypatch):
    stage(repo, "notes.md", ADDRESS)
    base = commit(repo, "docs: add notes")
    head = commit(repo, "docs: explain")
    assert scan_outgoing.main(["--push"]) == 1

    monkeypatch.setenv("PRE_COMMIT_FROM_REF", base)
    monkeypatch.setenv("PRE_COMMIT_TO_REF", head)
    assert scan_outgoing.main(["--push"]) == 0


def test_scanner_failure_is_not_a_pass(repo, monkeypatch, tmp_path):
    broken = tmp_path / "broken.toml"
    broken.write_text("[[rules]")
    monkeypatch.setattr(scan_outgoing, "CONFIG", broken)

    with pytest.raises(SystemExit, match="gitleaks failed"):
        scan_outgoing.main(["--tree"])
