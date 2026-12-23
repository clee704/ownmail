"""Tests for printing text from mail and servers."""

import json
import re
import sqlite3
from contextlib import closing
from unittest.mock import patch

import pytest

from ownmail.archive import EmailArchive
from ownmail.cli import _report_skipped_folders, cmd_search, cmd_trash
from ownmail.commands import _print_file_list, cmd_list_unknown, cmd_reconcile
from ownmail.sanitizer import HtmlSanitizer
from ownmail.terminal import printable

HOSTILE = "a\x1b]0;b\x07c\x9b2Jd\re\nf"
PLAIN = "a\ufffd]0;b\ufffdc\ufffd2Jd e f"


@pytest.fixture
def hostile_archive(temp_dir):
    """An archive with one message whose metadata holds control characters."""
    archive = EmailArchive(temp_dir, {})
    raw = b"From: a@example.com\nSubject: x\x1b[2Jy\nDate: never\x1b[2J\n\nbody\n"
    (temp_dir / "a.eml").write_bytes(raw)
    archive.db.mark_downloaded("a", "a", "a.eml", account=HOSTILE)
    archive.db.index_email("a", f"invoice {HOSTILE}", HOSTILE, "to@example.com", HOSTILE, HOSTILE, "")
    return archive


def printed(capsys):
    out = capsys.readouterr().out
    assert re.findall("[\x00-\x09\x0b-\x1f\x7f-\x9f]", out) == []
    return out


def test_printable_keeps_lines_only_when_asked():
    assert printable(HOSTILE) == PLAIN
    assert printable("a\tb\nc\x1b\r", multiline=True) == "a\tb\nc\ufffd\ufffd"
    assert printable("제목 é") == "제목 é"
    assert printable(ValueError("x\x85")) == "x\ufffd"


def test_search_results_cannot_control_the_terminal(hostile_archive, capsys):
    with closing(sqlite3.connect(hostile_archive.db.db_path)) as conn, conn:
        conn.execute("UPDATE emails SET email_date = '2024-01-15T00:00:00'")
    cmd_search(hostile_archive, "invoice")
    out = printed(capsys)
    assert f"  From: {PLAIN}\n  Subject: invoice {PLAIN}\n" in out


def test_trash_cannot_control_the_terminal(hostile_archive, capsys):
    with closing(sqlite3.connect(hostile_archive.db.db_path)) as conn, conn:
        conn.execute("UPDATE emails SET trashed_at = '2025-03-04T05:06:07'")
    cmd_trash(hostile_archive)
    assert PLAIN in printed(capsys)


def test_unknown_emails_cannot_control_the_terminal(hostile_archive, capsys):
    cmd_list_unknown(hostile_archive, verbose=True)
    out = printed(capsys)
    assert f"  {PLAIN}: 1 emails" in out
    assert "Date header: never\ufffd[2J\n      Subject: x\ufffd[2Jy..." in out


def test_folder_and_account_names_cannot_control_the_terminal(hostile_archive, capsys):
    _report_skipped_folders([HOSTILE])
    _print_file_list([HOSTILE], "Files", verbose=True)
    hostile_archive.config["sources"] = [{"name": "mail", "type": "imap", "account": "a@example.com"}]
    cmd_reconcile(hostile_archive)
    assert printed(capsys).count(PLAIN) == 3


def test_sanitizer_errors_cannot_control_the_terminal(caplog):
    sanitizer = HtmlSanitizer()
    sanitizer._available = True
    lines = [f"{HOSTILE}\n", json.dumps({"id": 1, "error": HOSTILE})]
    with (
        patch.object(sanitizer, "_process") as process,
        patch("ownmail.sanitizer._readline", side_effect=lines),
    ):
        process.poll.return_value = None
        sanitizer.sanitize("<p>")
    assert len(caplog.messages) == 2
    assert not any("\x1b" in message or "\x9b" in message for message in caplog.messages)
