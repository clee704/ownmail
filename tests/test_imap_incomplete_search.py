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


def uids_last(answer, flags):
    """Move each UID behind the literal and some flags, where the protocol allows it too."""
    rows = []
    for row in answer[1]:
        if isinstance(row, tuple):
            uid = re.search(rb"UID [0-9]+ ", row[0])[0]
            rows.append((row[0].replace(uid, b""), row[1]))
        else:
            rows.append(flags + b" " + uid.strip() + row if row == b")" else row)
    return answer[0], rows


@pytest.mark.parametrize("flags", [b"", b" flags (UID 1)"])
def test_uid_after_the_contents_names_the_message(archive, flags):
    server = Mailbox()
    uids = {server.add("Archive", mail(name)): mail(name) for name in ("one", "two", "three")}
    server.transform = lambda command, answer: uids_last(answer, flags) if command == "fetch" else answer
    result = archive.backup(connect(server))
    assert (result["success_count"], result["error_count"]) == (3, 0)
    with sqlite3.connect(archive.db.db_path) as conn:
        rows = conn.execute("SELECT provider_id, filename FROM emails").fetchall()
    found = {int(re.search(r"\d+$", name)[0]): (archive.archive_dir / path).read_bytes() for name, path in rows}
    assert found == uids


@pytest.mark.parametrize("rest", [[b")", b"2 (UID 2 FLAGS (\\Seen))"], [b" UID 2 UID 1)"]])
def test_uid_that_can_be_of_another_message_is_not_used(archive, rest):
    """Its contents would be saved as another message."""
    server = Mailbox()
    server.add("Archive", mail("one"))
    assert server.add("Archive", mail("two")) == 2

    def answer(command, answer):
        if command != "fetch" or b"BODY[]" not in answer[1][0][0]:
            return answer
        head, raw = answer[1][0]
        return "OK", [(re.sub(rb"UID [0-9]+ ", b"", head), raw), *rest]

    server.transform = answer
    assert archive.backup(connect(server))["success_count"] == 0
    assert owned_rows(archive) == []


@pytest.mark.parametrize("doubt", [None, "warning", "erased", "cut name", "fewer", "unreadable", "no answer"])
def test_search_in_parts_reports_a_doubt_about_any_part(monkeypatch, doubt):
    monkeypatch.setattr(live_imap, "SEARCH_MESSAGES", 2)
    conn = MagicMock(untagged_responses={"EXISTS": [b"5"]})
    asked = []

    def search(criterion):
        conn.untagged_responses.pop("NO", None)  # As imaplib does before each command
        asked.append(criterion)
        assert len(asked) <= 3  # Arriving mail must not keep the search going
        first, last = map(int, criterion.split(":"))
        if first == 1 and doubt == "warning":
            conn.untagged_responses["NO"] = [b"Not all searched"]
        if first == 1 and doubt == "erased":
            conn.untagged_responses["EXPUNGE"] = [b"1"]
        if first == 1 and doubt == "cut name":
            conn.untagged_responses["E"] = [b"1"]  # All that imaplib keeps of "* 1 Expunge"
        if first == 1 and doubt in {"fewer", "unreadable"}:
            conn.untagged_responses["EXISTS"].append(b"2" if doubt == "fewer" else b"")
        else:  # Mail arrives with every part
            conn.untagged_responses["EXISTS"].append(b"%d" % (last + 5))
        return [] if first == 1 and doubt == "no answer" else list(range(first, last + 1))

    found = live_imap.search_in_parts(conn, "ALL", search)
    shrunk = doubt in {"erased", "cut name", "fewer", "unreadable"}
    assert found == list(range(3 if doubt == "no answer" else 1, 3 if shrunk else 6))
    assert asked == (["1:2"] if shrunk else ["1:2", "3:4", "5:5"])  # A server can refuse a number that is gone
    assert bool(conn.untagged_responses.get("NO")) is bool(doubt)
    assert not live_imap.lists_all(conn, found)  # The caller asks this after a warning, and mail arrived


@pytest.mark.parametrize("following,long", [(b"51", False), (b"52", True), (b"0", True), (b"0051", True)])
def test_range_leaves_room_for_mail_that_arrives_before_the_search(monkeypatch, following, long):
    monkeypatch.setattr(live_imap, "SEARCH_MESSAGES", 100)
    conn = MagicMock(untagged_responses={"EXISTS": [b"101"], "UIDNEXT": [following]})
    assert live_imap.range_is_long(conn, 1) is long


def test_repeated_uid_does_not_make_a_warned_list_complete():
    assert not live_imap.lists_all(MagicMock(untagged_responses={"EXISTS": [b"3"]}), [1, 3, 3])


@ACTIVE
def test_part_of_a_search_without_an_answer_is_asked_again_by_the_next_run(archive, monkeypatch, active):
    monkeypatch.setattr(live_imap, "SEARCH_MESSAGES", 2)
    server = Mailbox()
    download = sync if active else EmailArchive.backup
    for name in ("one", "two", "three"):
        server.add("Archive", mail(name))
    search = server._search
    server._search = lambda options, criterion: ("OK", [None]) if criterion == "1:2" else search(options, criterion)
    download(archive, connect(server))
    assert mail("one") not in saved(archive)

    server._search = search
    download(archive, connect(server))
    assert saved(archive) == sorted(mail(name) for name in ("one", "two", "three"))


@ACTIVE
def test_message_before_one_that_arrives_during_a_warned_search_is_downloaded(archive, monkeypatch, active):
    monkeypatch.setattr(live_imap, "SEARCH_MESSAGES", 2)
    server = Mailbox()
    download = sync if active else EmailArchive.backup
    for name in ("one", "two", "three"):
        server.add("Archive", mail(name))
    download(archive, connect(server))

    search = server._search

    def arriving(options, criterion):
        if criterion != "UID 4:*":
            return search(options, criterion)
        server.add("Archive", mail("four"))
        newest = server.add("Archive", mail("five"))
        return warned(server, ("OK", [b"%d" % newest]))

    server._search = arriving
    download(archive, connect(server))
    server._search = search
    download(archive, connect(server))
    assert saved(archive) == sorted(mail(name) for name in ("one", "two", "three", "four", "five"))


def test_only_a_search_for_all_messages_is_sent_in_parts(archive, monkeypatch):
    """It is not known whether Gmail accepts message numbers together with its own search terms."""
    monkeypatch.setattr(live_imap, "SEARCH_MESSAGES", 2)
    server = Mailbox()
    for name in ("one", "two", "three"):
        server.add("Archive", mail(name))
    sync(archive, connect(server))
    server.commands.clear()
    server.add("Archive", mail("four"))
    assert sync(archive, connect(server))["success_count"] == 1
    searches = [command[3] for command in server.commands if command[:2] == ("search", "Archive")]
    assert searches[:3] == ["DRAFT", "KEYWORD $submitpending", "UID 4:*"]  # Then it reads the message
