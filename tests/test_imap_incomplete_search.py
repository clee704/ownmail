"""Downloads from a server whose search comes with a warning, or that sends a UID after the contents."""

import re
import sqlite3
from unittest.mock import MagicMock

import pytest

from ownmail.archive import EmailArchive
from ownmail.providers import live_imap
from tests.test_imap_cleanup import Mailbox, connect, mail, warned
from tests.test_imap_cut_short import saved
from tests.test_live_sync import owned_rows, sync

ACTIVE = pytest.mark.parametrize("active", [False, True], ids=["ordinary", "active"])


@pytest.fixture
def archive(tmp_path):
    return EmailArchive(tmp_path / "archive")


def warn(server, *hidden):
    """Warn on every search, and leave these messages out."""
    server.transform = lambda command, answer: (
        warned(server, ("OK", [b" ".join(uid for uid in (answer[1][0] or b"").split() if int(uid) not in hidden)]))
        if command == "search"
        else answer
    )


def stop_warning(server):
    server.transform = lambda command, answer: answer


@ACTIVE
@pytest.mark.parametrize("earlier", [False, True], ids=["first run", "later run"])
def test_message_that_a_warned_search_leaves_out_is_downloaded_by_the_next_run(archive, active, earlier):
    server = Mailbox()
    download = sync if active else EmailArchive.backup
    known = [mail("known")] if earlier else []
    for raw in known:
        server.add("Archive", raw)
        download(archive, connect(server))
    missed = server.add("Archive", mail("missed"))
    server.add("Archive", mail("newer"))

    warn(server, missed)
    download(archive, connect(server))
    assert saved(archive) == sorted([*known, mail("newer")])

    stop_warning(server)
    download(archive, connect(server))
    assert saved(archive) == sorted([*known, mail("newer"), mail("missed")])


@ACTIVE
def test_warned_search_that_finds_every_message_keeps_the_position(archive, active):
    server = Mailbox()
    download = sync if active else EmailArchive.backup
    warn(server)
    for name in ("one", "two"):
        server.add("Archive", mail(name))
        assert download(archive, connect(server))["success_count"] == 1
    server.commands.clear()
    assert download(archive, connect(server))["success_count"] == 0
    assert not [command for command in server.commands if command[:2] == ("fetch", "Archive")]


def uids_last(answer):
    """Move each UID behind the literal, where the protocol allows it too."""
    rows = []
    for row in answer[1]:
        if isinstance(row, tuple):
            uid = re.search(rb"UID [0-9]+ ", row[0])[0]
            rows.append((row[0].replace(uid, b""), row[1]))
        else:
            rows.append(b" " + uid.strip() + row if row == b")" else row)
    return answer[0], rows


def test_uid_after_the_contents_names_the_message(archive):
    server = Mailbox()
    uids = {server.add("Archive", mail(name)): mail(name) for name in ("one", "two", "three")}
    server.transform = lambda command, answer: uids_last(answer) if command == "fetch" else answer
    result = archive.backup(connect(server))
    assert (result["success_count"], result["error_count"]) == (3, 0)
    with sqlite3.connect(archive.db.db_path) as conn:
        rows = conn.execute("SELECT provider_id, filename FROM emails").fetchall()
    found = {int(re.search(r"\d+$", name)[0]): (archive.archive_dir / path).read_bytes() for name, path in rows}
    assert found == uids


def test_uid_of_another_line_does_not_name_the_message(archive):
    """Its contents would be saved as another message."""
    server = Mailbox()
    server.add("Archive", mail("one"))
    other = server.add("Archive", mail("two"))

    def answer(command, answer):
        if command != "fetch" or b"BODY[]" not in answer[1][0][0]:
            return answer
        head, raw = answer[1][0]
        return "OK", [(re.sub(rb"UID [0-9]+ ", b"", head), raw), b")", b"2 (UID %d FLAGS (\\Seen))" % other]

    server.transform = answer
    assert archive.backup(connect(server))["success_count"] == 0
    assert owned_rows(archive) == []


@pytest.mark.parametrize("doubt", [None, "warning", "erased"])
def test_search_in_parts_reports_a_doubt_about_any_part(monkeypatch, doubt):
    monkeypatch.setattr(live_imap, "SEARCH_MESSAGES", 2)
    conn = MagicMock(untagged_responses={"EXISTS": [b"5"]})
    asked = []

    def search(criterion):
        conn.untagged_responses.pop("NO", None)  # As imaplib does before each command
        asked.append(criterion)
        if len(asked) == 1 and doubt == "warning":
            conn.untagged_responses["NO"] = [b"Not all searched"]
        if len(asked) == 1 and doubt == "erased":
            conn.untagged_responses["EXPUNGE"] = [b"1"]
        return [len(asked)]

    assert live_imap.search_in_parts(conn, "DRAFT", search) == [1, 2, 3]
    assert asked == ["1:2 DRAFT", "3:4 DRAFT", "5:* DRAFT"]
    assert bool(conn.untagged_responses.get("NO")) is bool(doubt)
