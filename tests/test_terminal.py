"""Tests for printing text from mail and servers."""

import json
import re
import sqlite3
from contextlib import closing
from unittest.mock import MagicMock, patch

import pytest

from ownmail.archive import EmailArchive
from ownmail.cli import _report_skipped_folders, cmd_download, cmd_search, cmd_trash
from ownmail.commands import _print_file_list, cmd_list_unknown, cmd_reconcile
from ownmail.database import ArchiveDatabase
from ownmail.providers.base import ConnectionLost
from ownmail.providers.imap import ImapProvider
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


@pytest.mark.parametrize("multiline", [False, True])
def test_printable_replaces_direction_controls_and_line_separators(multiline):
    for code in (*range(0x202A, 0x202F), *range(0x2066, 0x206A)):
        assert printable(f"a{chr(code)}b", multiline) == "a\ufffdb"
    for code in (0x2028, 0x2029):
        assert printable(f"a{chr(code)}b", multiline) == ("a\ufffdb" if multiline else "a b")
    assert printable("שלום\u200f \u200eab", multiline) == "שלום\u200f \u200eab"


def test_search_errors_cannot_control_the_terminal(capsys):
    conn = MagicMock()
    conn.execute.side_effect = sqlite3.OperationalError(f"fts5: {HOSTILE}")
    assert ArchiveDatabase._search_rows(conn, "", [], raise_fts_errors=False) == []
    assert printed(capsys) == f"[db.search] FTS5 error: fts5: {PLAIN}\n"


def test_sync_state_cannot_control_the_terminal(temp_dir, capsys):
    provider = MagicMock(source_name="mail", account="a@example.com")
    provider.name = "imap"
    provider.get_new_message_ids.return_value = ([], None)
    provider.get_current_sync_state.return_value = None
    archive = EmailArchive(temp_dir, {})
    archive.db.set_sync_state("a@example.com", "sync_state", HOSTILE)
    archive.backup(provider, verbose=True)
    assert f"Sync state: {PLAIN}\n" in capsys.readouterr().out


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


def test_imported_file_names_cannot_control_the_terminal(temp_dir, capsys):
    source = temp_dir / "source"
    source.mkdir()
    (source / "x\x1b[2Jy.eml").write_bytes(b"From: a@example.com\n\nbody\n")
    archive = EmailArchive(temp_dir / "archive", {})
    archive.import_path(source, dry_run=True)
    with patch.object(archive, "_save_email", side_effect=OSError(HOSTILE)):
        assert archive.import_path(source)["error_count"] == 1
    out = capsys.readouterr().out.replace("\r\033[K", "")  # ownmail's own progress line
    assert "\x1b" not in out
    assert out.count("x\ufffd[2Jy.eml") == 3
    assert PLAIN in out


def test_server_folder_names_cannot_control_the_terminal(capsys):
    provider = ImapProvider("a@example.com", MagicMock(), host="imap.example.com")
    provider._conn = MagicMock()
    provider._conn.list.return_value = ("OK", [b'(\\HasNoChildren) "/" "x\x1b[2Jy"'])
    provider._conn.select.return_value = ("NO", [b""])
    provider.get_all_message_ids()
    out = capsys.readouterr().out.replace("\033[K", "")
    assert "Scanning: x\ufffd[2Jy..." in out
    assert "\x1b" not in out


@pytest.mark.parametrize("step", ["authenticate", "download_message", "get_current_sync_state"])
def test_a_lost_connection_cannot_control_the_terminal(temp_dir, capsys, step):
    provider = MagicMock(source_name="mail", account="a@example.com", download_batch_size=1)
    provider.name = "imap"
    provider.get_new_message_ids.return_value = (["1"], None)
    provider.download_message.return_value = (b"From: a@example.com\n\nbody\n", [])
    getattr(provider, step).side_effect = ConnectionLost(HOSTILE)
    auth = {"secret_ref": "keychain:mail"}
    source = {"name": "mail", "type": "imap", "account": "a@example.com", "host": "imap.example.com", "auth": auth}
    with patch("ownmail.providers.imap.ImapProvider", return_value=provider):
        assert not cmd_download(EmailArchive(temp_dir, {}), {"sources": [source]})
    out = capsys.readouterr().out.replace("\r\033[K", "")  # ownmail's own progress line
    assert PLAIN in out
    assert "\x1b" not in out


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
