"""IMAP cleanup moves one verified message to Trash and holds conversations that are still open."""

import imaplib
import re
import sqlite3
from contextlib import closing
from unittest.mock import MagicMock

import pytest

from ownmail import cleanup, cleanup_prepare, cli, sidecar
from ownmail.archive import EmailArchive
from ownmail.cleanup import run_cleanup
from ownmail.cleanup_prepare import prepare_cleanup
from ownmail.cleanup_verify import iter_candidate_ids
from ownmail.commands import cmd_rebuild
from ownmail.live import LiveLookupError
from ownmail.providers import imap_cleanup
from ownmail.providers.base import ConnectionLost
from ownmail.providers.imap import ImapProvider
from ownmail.providers.live_imap import _message_id
from tests.test_cleanup import files
from tests.test_cleanup_prepare import save_legacy
from tests.test_live_sync import owned_rows, sync

CHANGES = {"move", "copy", "store", "expunge"}
MOVE, COPY = "IMAP4rev1 UIDPLUS MOVE", "IMAP4rev1 UIDPLUS"  # Capabilities for the two ways to move a message


def mail(name, **headers):
    lines = [f"Subject: {name}", "From: sender@example.test"]
    headers = {"date": "Mon, 01 Jan 2024 12:00:00 +0000", "message_id": f"<{name}@example.test>"} | headers
    lines += [f"{key.replace('_', '-')}: {value}" for key, value in headers.items() if value]
    return ("\r\n".join(lines) + f"\r\n\r\nBody of {name}").encode()


def warned(mailbox, answer):
    """An answer to which the server adds a warning."""
    mailbox.untagged_responses["NO"] = [b"Some messages could not be searched"]
    return answer


class Mailbox:
    """An IMAP server in memory, with hooks to interfere before or after a command."""

    def __init__(self, features=MOVE):
        self.features = features
        self.attributes = {"INBOX": "", "Drafts": r"\Drafts", "Sent": r"\Sent", "Archive": "", "Trash": r"\Trash"}
        self.folders = {name: {} for name in self.attributes}  # Folder -> {uid: (raw, flags)}
        self.validity = dict.fromkeys(self.attributes, "10")
        self.last_uid = 0
        self.read_only = set()
        self.silent = False  # Send no result line when a search finds nothing, as iCloud does
        self.selected = self.copied = None
        self.untagged_responses = {}  # As in imaplib: what the server adds on its own
        self.tagpre, self.tagnum = b"TEST", 0  # As in imaplib: the tag of the next command
        self.writable = False
        self.commands = []
        self.before = lambda command, args: None
        self.after = lambda command, args: None
        self.transform = lambda command, answer: answer

    def add(self, folder, raw, *flags):
        self.folders.setdefault(folder, {})
        self.attributes.setdefault(folder, "")
        self.validity.setdefault(folder, "10")
        self.last_uid = self.next_uid()
        self.folders[folder][self.last_uid] = (raw, set(flags))
        return self.last_uid

    def next_uid(self):
        return max([self.last_uid, *(uid for messages in self.folders.values() for uid in messages)]) + 1

    def contents(self):
        return {folder: [raw for raw, _ in messages.values()] for folder, messages in self.folders.items()}

    def changes(self):
        return [command for command in self.commands if command[0] in CHANGES]

    def capability(self):
        return "OK", [self.features.encode()]

    def list(self):
        self.untagged_responses.pop("NO", None)
        return self.transform("list", ("OK", self._list()))

    def _list(self):
        return [f'({flags}) "/" "{name}"'.encode() for name, flags in self.attributes.items()]

    def select(self, folder, readonly):
        name = folder[1:-1]
        self.before("select", (name, readonly))
        if not readonly and name in self.read_only:
            raise imaplib.IMAP4.readonly("not writable")
        if name not in self.folders:
            return "NO", [b"Mailbox does not exist"]
        self.selected, self.writable = name, not readonly
        self.untagged_responses.clear()
        self.untagged_responses["UIDNEXT"] = [str(self.next_uid()).encode()]
        self.untagged_responses["EXISTS"] = [str(len(self.folders[name])).encode()]
        self.commands.append(("select", name))
        return "OK", self.untagged_responses["EXISTS"]

    def response(self, code):
        if code == "COPYUID":
            answer, self.copied = self.copied, None
            return code, [answer]
        if code == "NO":
            return code, [None]  # imaplib never returns a warning here
        if code in ("EXISTS", "EXPUNGE", "ESEARCH", "UIDNEXT"):
            return code, self.untagged_responses.pop(code, [None])
        if code == "FLAGS":
            return code, [rb"(\Seen \Answered \Flagged \Deleted \Draft)"]
        return code, [self.validity[self.selected].encode()]

    def uid(self, command, *args):
        self.commands.append((command, self.selected, *args))
        self.untagged_responses.pop("NO", None)
        self.tagnum += 1
        count = len(self.folders[self.selected])
        self.before(command, args)
        if len(self.folders[self.selected]) != count:
            # imaplib keeps the older counts before the new one
            self.untagged_responses.setdefault("EXISTS", []).append(str(len(self.folders[self.selected])).encode())
        assert self.writable or command not in CHANGES
        answer = self.transform(command, getattr(self, "_" + command)(*args))
        self.after(command, args)
        return answer

    def _search(self, options, criterion):
        messages = self.folders[self.selected]
        if criterion == "DRAFT":
            found = [uid for uid, (_, flags) in messages.items() if r"\Draft" in flags]
        elif criterion.startswith("KEYWORD "):
            found = [uid for uid, (_, flags) in messages.items() if "$SubmitPending" in flags]
        elif re.fullmatch(r"[0-9]+:[0-9]+", criterion):  # Numbers of messages
            first, last = map(int, criterion.split(":"))
            found = list(messages)[first - 1 : last]
        elif ":" in criterion:
            first, last = criterion.removeprefix("UID ").split(":")
            found = [uid for uid in messages if int(first) <= uid and (last == "*" or uid <= int(last))]
        elif criterion.startswith("UID "):
            found = [uid for uid in messages if str(uid) in criterion[4:].split(",")]
        else:
            assert criterion == "ALL"
            found = list(messages)
        if options:
            assert (options, "ESEARCH" in self.features) == ("RETURN (COUNT)", True)
            self.untagged_responses["ESEARCH"] = [f'(TAG "TEST{self.tagnum - 1}") UID COUNT {len(found)}'.encode()]
            return "OK", [None]
        if self.silent and not found:
            return "OK", [None]
        return "OK", [" ".join(map(str, found)).encode()]

    def _fetch(self, uids, fields):
        rows = []
        for uid in map(int, uids.split(",")):
            if uid not in self.folders[self.selected]:
                continue
            raw, flags = self.folders[self.selected][uid]
            if fields == "(UID RFC822.SIZE)":
                rows.append(f"1 (UID {uid} RFC822.SIZE {len(raw)})".encode())
                continue
            if "HEADER.FIELDS" in fields:
                names = re.search(r"FIELDS \(([^)]*)\)", fields)[1].lower().split()
                header = re.split(rb"\r\n(?![ \t])", raw.split(b"\r\n\r\n")[0])
                size = f" RFC822.SIZE {len(raw)}" if "RFC822.SIZE" in fields else ""
                kept = [line for line in header if line.split(b":")[0].decode().lower() in names]
                raw = b"".join(line + b"\r\n" for line in kept) + b"\r\n"
                metadata = f"1 (UID {uid}{size} BODY[HEADER.FIELDS ({' '.join(names).upper()})]"
            else:
                metadata = f"1 (UID {uid} FLAGS ({' '.join(sorted(flags))})"
            if "BODY" not in fields:
                rows.append(metadata.encode() + b")")
                continue
            if "HEADER.FIELDS" not in fields:
                assert "RFC822.SIZE BODY.PEEK[]" in fields
                metadata += f" RFC822.SIZE {len(raw)} BODY[]"
            rows += [(f"{metadata} {{{len(raw)}}}".encode(), raw), b")"]
        return "OK", rows

    def _copy(self, uid, folder):
        if int(uid) in self.folders[self.selected]:
            new = self.add(folder[1:-1], self.folders[self.selected][int(uid)][0])
            self.copied = f"10 {uid} {new}".encode()
        return "OK", [None]

    def _store(self, uid, action, flags):
        assert (action, flags) == ("+FLAGS.SILENT", r"(\Deleted)")
        self.folders[self.selected][int(uid)][1].add(r"\Deleted")
        return "OK", [None]

    def _expunge(self, uid):
        assert r"\Deleted" in self.folders[self.selected].pop(int(uid))[1]
        return "OK", [None]

    def _move(self, uid, folder):
        self._copy(uid, folder)
        self.folders[self.selected].pop(int(uid), None)
        return "OK", [None]


def connect(mailbox, *, allow_cleanup=True, **options):
    provider = ImapProvider(
        "reader@example.test",
        MagicMock(),
        host="imap.example.test",
        source_name="mail",
        allow_cleanup=allow_cleanup,
        **options,
    )
    provider._conn = mailbox
    return provider


def source(provider):
    return {"name": provider.source_name, "account": provider.account, "type": "imap", "host": "imap.example.test"}


def capture(archive, mailbox):
    assert sync(archive, connect(mailbox))["error_count"] == 0
    mailbox.commands.clear()


def clean(archive, mailbox, *, apply=True, **kwargs):
    provider = connect(mailbox, **kwargs)
    events = []
    result = run_cleanup(archive.archive_dir, source(provider), provider, apply=apply, report=events.append)
    return result, [(event["status"], event["reason"]) for event in events]


@pytest.fixture
def archive(tmp_path):
    archive = EmailArchive(tmp_path / "archive")
    (archive.archive_dir / ".sidecar.lock").touch()  # Made by the first change of a sidecar
    return archive


@pytest.fixture(params=[MOVE, COPY])
def mailbox(request):
    return Mailbox(request.param)


def test_preview_changes_nothing_and_apply_moves_only_the_finished_message(archive, mailbox):
    filed, unfinished, marked = mail("filed"), mail("unfinished"), mail("marked")
    uid = mailbox.add("Archive", filed)
    mailbox.add("INBOX", unfinished)
    capture(archive, mailbox)
    other = mailbox.add("Archive", marked, r"\Deleted")  # Another mail program waits to erase this one
    before, owned = mailbox.contents(), files(archive.archive_dir)

    assert clean(archive, mailbox, apply=False) == (
        {"checked": 1, "eligible": 1, "held": 0, "trashed": 0, "errors": 0, "interrupted": False},
        [("eligible", None)],
    )
    assert mailbox.contents() == before
    assert mailbox.changes() == []

    assert clean(archive, mailbox)[1] == [("trashed", None)]
    assert mailbox.contents() == {**before, "Archive": [marked], "Trash": [filed]}
    assert mailbox.changes() == (
        [("move", "Archive", str(uid), '"Trash"')]
        if "MOVE" in mailbox.features
        else [
            ("copy", "Archive", str(uid), '"Trash"'),
            ("store", "Archive", str(uid), "+FLAGS.SILENT", r"(\Deleted)"),
            ("expunge", "Archive", str(uid)),
        ]
    )
    assert other in mailbox.folders["Archive"]

    mailbox.commands.clear()
    assert clean(archive, mailbox)[1] == [("held", "Server copy is absent")]
    assert mailbox.changes() == []
    assert files(archive.archive_dir) == owned


@pytest.mark.parametrize(
    "folder,flags", [("INBOX", ()), ("Drafts", ()), ("Sent", (r"\Draft",)), ("Sent", ("$SubmitPending",))]
)
@pytest.mark.parametrize(
    "filed,active",
    [
        ({}, {"in_reply_to": "<filed@example.test>"}),
        ({}, {"references": "<start@example.test> <filed@example.test>"}),
        ({"in_reply_to": "<active@example.test>"}, {}),
        ({"references": "<start@example.test>"}, {"references": "<start@example.test>"}),
        ({}, {"message_id": "<filed@example.test>"}),
        ({"message_id": "<no-domain>"}, {"in_reply_to": "<no-domain>"}),
    ],
)
def test_linked_mail_is_held_until_the_conversation_is_finished(archive, filed, active, folder, flags):
    mailbox = Mailbox()
    mailbox.add("Archive", mail("filed", **filed))
    capture(archive, mailbox)
    uid = mailbox.add(folder, mail("active", **active), *flags)
    assert clean(archive, mailbox)[1] == [("held", "Linked to a message in Inbox or Drafts")]
    assert mailbox.changes() == []

    del mailbox.folders[folder][uid]
    mailbox.add(folder, mail("unrelated"), *flags)
    assert clean(archive, mailbox)[1] == [("trashed", None)]


def test_reply_in_a_second_drafts_folder_with_an_encoded_name_holds_the_message(archive):
    mailbox = Mailbox()
    mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    uid = mailbox.add("Entw&APw-rfe", mail("reply", in_reply_to="<filed@example.test>"))
    assert clean(archive, mailbox)[1] == [("held", "Linked to a message in Inbox or Drafts")]
    (draft,) = [message for message in connect(mailbox).list_live_messages().messages if message.state == "active"]
    assert draft.message_id == _message_id("Entw&APw-rfe", "10", uid)
    assert ("select", "Entw&APw-rfe") in mailbox.commands


def test_reply_protects_older_mail_that_only_a_filed_message_connects(archive):
    mailbox = Mailbox()
    mailbox.add("Archive", mail("first"))
    middle = mailbox.add("Archive", mail("middle", in_reply_to="<first@example.test>"))
    mailbox.add("Archive", mail("unrelated"))
    capture(archive, mailbox)
    del mailbox.folders["Archive"][middle]
    mailbox.add("INBOX", mail("last", in_reply_to="<middle@example.test>"))
    result, events = clean(archive, mailbox)
    assert (result["trashed"], result["held"]) == (1, 2)
    assert sorted(events)[0] == ("held", "Linked to a message in Inbox or Drafts")
    assert mailbox.contents()["Trash"] == [mail("unrelated")]


def test_message_archived_during_a_run_completes_the_links_of_the_next_one(archive):
    mailbox = Mailbox()
    for name in ("one", "two", "newest"):
        uid = mailbox.add("Archive", mail(name))
    capture(archive, mailbox)
    del mailbox.folders["Archive"][uid]
    index = archive.archive_dir / "ownmail.db"
    newest = "(SELECT email_id FROM thread_inputs WHERE rowid = 3)"
    with closing(sqlite3.connect(index)) as conn, conn:
        assert conn.execute(f"SELECT message_id FROM thread_inputs WHERE email_id = {newest}").fetchone() == (
            "<newest@example.test>",
        )
        conn.execute(f"UPDATE emails SET account = 'other' WHERE email_id = {newest}")
    mailbox.add("INBOX", mail("last", in_reply_to="<middle@example.test>"))

    def download(command, args):
        if command == "move":
            mailbox.after = lambda command, args: None
            # The new message takes the row number of a deleted one, so counts show no change
            with closing(sqlite3.connect(index)) as conn, conn:
                conn.execute("DELETE FROM thread_inputs WHERE rowid = 3")
                conn.execute("DELETE FROM emails WHERE account = 'other'")
            [(left, _)] = mailbox.folders["Archive"].values()
            name = "one" if left == mail("one") else "two"
            uid = mailbox.add("Sent", mail("middle", in_reply_to=f"<{name}@example.test>"))
            state = mailbox.selected, mailbox.writable
            assert sync(archive, connect(mailbox))["error_count"] == 0
            mailbox.selected, mailbox.writable = state
            del mailbox.folders["Sent"][uid]

    mailbox.after = download
    assert [status for status, _ in clean(archive, mailbox)[1]][:2] == ["trashed", "held"]


def test_incomplete_link_index_holds_everything(archive):
    mailbox = Mailbox()
    mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    with closing(sqlite3.connect(archive.archive_dir / "ownmail.db")) as conn, conn:
        conn.execute("DELETE FROM thread_inputs")
    reason = "Conversation links are incomplete; run ownmail rebuild --threads-only"
    assert clean(archive, mailbox)[1] == [("held", reason)]
    assert mailbox.changes() == []


@pytest.mark.parametrize("folder", ["INBOX", "Drafts"])
def test_reply_that_arrives_during_a_run_protects_the_next_message(archive, folder):
    mailbox = Mailbox()
    for name in ("one", "two"):
        mailbox.add("Archive", mail(name))
    capture(archive, mailbox)

    def reply(command, args):
        if command == "move":
            [(left, _)] = mailbox.folders["Archive"].values()
            name = "one" if left == mail("one") else "two"
            mailbox.add(folder, mail("reply", in_reply_to=f"<{name}@example.test>"))

    mailbox.after = reply
    result, events = clean(archive, mailbox)
    assert [status for status, _ in events] == ["trashed", "held"]
    assert result["held"] == 1


def test_headers_of_known_mail_are_read_once_while_its_folder_keeps_its_uids(archive):
    mailbox = Mailbox()
    for number in range(3):
        mailbox.add("Archive", mail(f"filed{number}"))
    capture(archive, mailbox)
    active = mailbox.add("INBOX", mail("active"))
    assert clean(archive, mailbox, apply=False)[0]["eligible"] == 3
    headers = [command for command in mailbox.commands if command[0] == "fetch" and "HEADER" in command[3]]
    assert [command[1:3] for command in headers] == [("INBOX", str(active))]
    assert mailbox.commands.count(("select", "INBOX")) == 3

    provider = connect(mailbox)
    provider.verify_cleanup_account()
    assert provider._cleanup.active_identifiers() == {"<active@example.test>"}
    mailbox.folders["INBOX"][active] = (mail("renumbered"), set())
    mailbox.validity["INBOX"] = "11"
    assert provider._cleanup.active_identifiers() == {"<renumbered@example.test>"}


def test_ordinary_folders_are_searched_for_drafts_again_after_a_while(archive, monkeypatch):
    mailbox = Mailbox()
    provider = connect(mailbox)
    provider.verify_cleanup_account()
    now = 1000.0
    monkeypatch.setattr(imap_cleanup.time, "monotonic", lambda: now)
    assert provider._cleanup.active_identifiers() == frozenset()
    mailbox.add("Sent", mail("draft"), r"\Draft")
    now += imap_cleanup.FLAG_CHECK_SECONDS - 1
    assert provider._cleanup.active_identifiers() == frozenset()
    now += 1
    assert provider._cleanup.active_identifiers() == {"<draft@example.test>"}
    now += 1
    assert provider._cleanup.active_identifiers() == {"<draft@example.test>"}


@pytest.mark.parametrize(
    "damage",
    [
        lambda rows: rows[2:],
        lambda rows: [(rows[0][0], rows[0][1][:-1]), *rows[1:]],
        lambda rows: [(rows[0][0].replace(b"UID ", b"ID "), rows[0][1]), *rows[1:]],
        lambda rows: [(rows[0][0].replace(b"UID 2", b"UID 9"), rows[0][1]), *rows[1:]],
        lambda rows: [*rows, (rows[0][0][:-4] + b"{2}", b"\r\n"), b")"],
        lambda rows: [rows[0][0].replace(b"UID 2 ", b"")[:-4] + b'"")', b"2 (UID 2 FLAGS ())", *rows[2:]],
        lambda rows: [(rows[0][0].replace(b"UID 2 ", b""), rows[0][1]), b"2 (UID 2 FLAGS ())", *rows[2:]],
        lambda rows: [rows[0][0][:-4] + b"NIL)", *rows[2:]],
        lambda rows: [(rows[0][0].replace(b")] {", b")]<0> {"), rows[0][1]), *rows[1:]],
        lambda rows: [(rows[0][0].replace(b" REFERENCES", b""), rows[0][1]), *rows[1:]],
        lambda rows: [(re.sub(rb"HEADER[^]]*", b"TEXT", rows[0][0]), rows[0][1]), *rows[1:]],
    ],
)
def test_unread_inbox_headers_hold_everything(archive, damage):
    mailbox = Mailbox()
    mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    mailbox.add("INBOX", mail("first"))
    mailbox.add("INBOX", mail("second"))
    mailbox.transform = lambda command, answer: (
        (answer[0], damage(answer[1])) if command == "fetch" and mailbox.selected == "INBOX" else answer
    )
    [(status, reason)] = clean(archive, mailbox)[1]
    assert status == "held"
    assert re.fullmatch(
        "Unfinished mail could not be checked: IMAP "
        "(message headers are incomplete|fetch returned a duplicate identity)",
        reason,
    )
    assert mailbox.changes() == []


@pytest.mark.parametrize(
    "row",
    [
        b'1 (UID 2 BODY[HEADER.FIELDS (MESSAGE-ID REFERENCES IN-REPLY-TO)] "")',
        b'1 (BODY[HEADER.FIELDS ("in-reply-to" "message-id" "references")] "" UID 2)',
        b'1 (body[header.fields (message-id references in-reply-to)] "" UID 2)',
    ],
)
def test_inbox_message_without_link_headers_can_be_answered_with_an_empty_string(archive, row):
    mailbox = Mailbox()
    mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    assert mailbox.add("INBOX", mail("bare", message_id=None)) == 2
    mailbox.transform = lambda command, answer: (
        ("OK", [row]) if command == "fetch" and mailbox.selected == "INBOX" else answer
    )
    assert clean(archive, mailbox)[1] == [("trashed", None)]


@pytest.mark.parametrize("found", [b"", None])
def test_inbox_search_that_omits_mail_holds_everything(archive, found):
    mailbox = Mailbox()
    mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)

    def arrive(command, args):
        if command == "search" and mailbox.selected == "INBOX":  # After the folder was opened
            mailbox.add("INBOX", mail("reply", in_reply_to="<filed@example.test>"))

    mailbox.before = arrive
    mailbox.transform = lambda command, answer: (
        ("OK", [found]) if command == "search" and mailbox.selected == "INBOX" else answer
    )
    reason = "Unfinished mail could not be checked: IMAP search is incomplete"
    assert clean(archive, mailbox)[1] == [("held", reason)]
    assert mailbox.changes() == []


@pytest.mark.parametrize("criterion,flag", [("DRAFT", r"\Draft"), ("KEYWORD $submitpending", "$SubmitPending")])
def test_draft_that_a_search_misses_with_a_warning_is_found(archive, criterion, flag):
    mailbox = Mailbox()
    mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    mailbox.add("Archive", mail("reply", in_reply_to="<filed@example.test>"), flag)
    ordinary = mailbox._search
    mailbox._search = lambda _, searched: (
        warned(mailbox, ("OK", [b""])) if searched == criterion else ordinary(_, searched)
    )
    assert clean(archive, mailbox)[1][0] == ("held", "Linked to a message in Inbox or Drafts")
    assert mailbox.changes() == []


def test_flag_update_during_a_search_is_not_a_second_row_of_the_message(archive):
    mailbox = Mailbox()
    uid = mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    updates = []  # imaplib keeps these until the next fetch, or until a folder is opened
    ordinary = mailbox._search

    def search(_, criterion):
        if criterion != "DRAFT":
            return ordinary(_, criterion)
        updates.append(f"1 (UID {uid} FLAGS ())".encode())
        return warned(mailbox, ordinary(_, criterion))

    mailbox._search = search
    mailbox.before = lambda command, _: updates.clear() if command == "select" else None
    mailbox.transform = lambda command, answer: ("OK", updates + answer[1]) if command == "fetch" else answer
    assert clean(archive, mailbox)[1] == [("trashed", None)]


@pytest.mark.parametrize("features", [MOVE, COPY])
def test_server_that_sends_no_result_line_must_count_zero_matches(archive, features):
    mailbox = Mailbox(features)
    mailbox.silent = True
    mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    mailbox.add("Archive", mail("other"))
    before = mailbox.contents()
    reason = "The message was copied to Trash, but it can still be in its folder"
    assert clean(archive, mailbox)[1] == [("denied", reason)]

    mailbox = Mailbox(features + " ESEARCH")
    mailbox.silent = True
    for folder, messages in before.items():
        for raw in messages:
            mailbox.add(folder, raw)
    assert clean(archive, mailbox)[1] == [("trashed", None)]
    assert mailbox.contents() == {**before, "Archive": [mail("other")], "Trash": [mail("filed")]}
    assert not any(command[0] == "fetch" and command[1:3] == ("Archive", "1,2") for command in mailbox.commands)
    assert clean(archive, mailbox)[1] == [("held", "Server copy is absent")]


@pytest.mark.parametrize(
    "status,data,counts",
    [
        ("OK", None, ['(TAG "{}") UID COUNT 1']),
        ("OK", None, ['(TAG "{}") COUNT 0']),  # Not an answer to a UID search
        ("OK", None, [None]),
        ("NO", None, ['(TAG "{}") UID COUNT 0']),
        ("OK", None, ['(TAG "TEST0") UID COUNT 0']),  # From an earlier search
        ("OK", None, ["UID COUNT 0"]),
        ("OK", None, ['(TAG "{}") UID COUNT 1', '(TAG "{}") UID COUNT 0']),
        ("OK", b"1", ['(TAG "{}") UID COUNT 0']),
    ],
)
def test_lost_search_result_is_not_taken_for_an_empty_one(archive, status, data, counts):
    mailbox = Mailbox(MOVE + " ESEARCH")
    uid = mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    mailbox.add("Archive", mail("other"))
    ordinary = mailbox._search

    def search(options, criterion):
        if criterion != f"UID {uid}" or uid in mailbox.folders["Archive"]:
            return ordinary(options, criterion)
        if not options:
            return "OK", [None]
        tag = f"TEST{mailbox.tagnum - 1}"
        mailbox.untagged_responses["ESEARCH"] = [count and count.format(tag).encode() for count in counts]
        return status, [data]

    mailbox._search = search
    assert [status for status, _ in clean(archive, mailbox)[1]] == ["denied"]


def test_count_with_a_warning_is_not_taken_for_an_empty_result(archive):
    mailbox = Mailbox(MOVE + " ESEARCH")
    mailbox.silent = True
    mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    mailbox.add("Archive", mail("other"))
    ordinary = mailbox._search
    mailbox._search = lambda options, criterion: (
        warned(mailbox, ordinary(options, criterion)) if options else ordinary(options, criterion)
    )
    assert [status for status, _ in clean(archive, mailbox)[1]] == ["denied"]


@pytest.mark.parametrize("folder", ["INBOX", "Archive"])
def test_complete_search_with_a_warning_holds_the_message(archive, folder):
    mailbox = Mailbox()
    mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    ordinary = mailbox.response  # An unknown flag, so an ordinary folder is read completely
    mailbox.response = lambda code: (code, [rb"(\Seen \Later)"]) if code == "FLAGS" else ordinary(code)
    mailbox.transform = lambda command, answer: (
        warned(mailbox, answer) if command == "search" and mailbox.selected == folder else answer
    )
    reason = (
        "Unfinished mail could not be checked: "
        "The IMAP server gave a warning with a search, so the result can be incomplete"
    )
    assert clean(archive, mailbox)[1] == [("held", reason)]
    assert mailbox.changes() == []


def test_mail_erased_during_the_inbox_search_does_not_hide_a_reply(archive):
    mailbox = Mailbox()
    for name in ("one", "two"):
        mailbox.add("Archive", mail(name))
    known = mailbox.add("INBOX", mail("other"))
    capture(archive, mailbox)

    def replace_known(command, args):  # The search answer still has the UID of the erased message
        if command == "search" and mailbox.selected == "INBOX" and mailbox.changes():
            mailbox.folders["INBOX"].pop(known)
            mailbox.add("INBOX", mail("reply", in_reply_to="<two@example.test>"))
            mailbox.untagged_responses["EXPUNGE"] = [b"1"]

    mailbox.after = replace_known
    reason = "Unfinished mail could not be checked: IMAP search is incomplete"
    assert clean(archive, mailbox)[1] == [("trashed", None), ("held", reason)]


@pytest.mark.parametrize("prepared", [False, True])
def test_folder_that_opens_with_a_warning_is_not_taken_as_complete(archive, mailbox, prepared):
    """The message count of such a folder can leave out the same messages as its search."""
    mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    hiding = "INBOX"
    if prepared:
        refile(mailbox)
        hiding = "Work"
        mailbox.add("Work", mail("filed"))
    else:
        mailbox.add("INBOX", mail("reply", in_reply_to="<filed@example.test>"))
    select, search = mailbox.select, mailbox._search

    def open_folder(folder, readonly):
        status, data = select(folder, readonly)
        if mailbox.selected == hiding:
            mailbox.untagged_responses["EXISTS"] = data = [b"0"]
            warned(mailbox, None)
        return status, data

    mailbox.select = open_folder
    mailbox._search = lambda *args: ("OK", [b""]) if mailbox.selected == hiding else search(*args)
    if prepared:
        assert prepare(archive, mailbox)[1] == [("held", f"{ABSENT}, and {UNREAD}Work"), ("error", MISSED + "Work")]
    else:
        ((status, reason),) = clean(archive, mailbox)[1]
        assert status == "held" and "gave a warning on opening a folder" in reason
    assert mailbox.changes() == []


def test_linked_draft_that_an_incomplete_search_leaves_out_holds_the_message(archive, mailbox):
    mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    draft = mailbox.add("Work", mail("draft", in_reply_to="<filed@example.test>"), r"\Draft")
    mailbox.add("Work", mail("other"))
    response, search = mailbox.response, mailbox._search
    # Without usable flags from the folder, the drafts are found among all messages
    mailbox.response = lambda code: (code, [None]) if code == "FLAGS" else response(code)

    def leave_out(options, criterion):
        status, data = search(options, criterion)
        return status, [b" ".join(uid for uid in data[0].split() if int(uid) != draft)]

    mailbox._search = leave_out
    reason = "Unfinished mail could not be checked: IMAP search is incomplete"
    assert clean(archive, mailbox)[1] == [("held", reason)]


@pytest.mark.parametrize(
    "update,status",
    [
        (rb"1 (FLAGS (\Draft))", "held"),
        (rb"1 (FLAGS (\Later))", "held"),
        (rb"1 (FLAGS (\Seen))", "trashed"),
        (rb"1 (UID 999 FLAGS (\Deleted))", "trashed"),
    ],
)
def test_flag_update_during_the_last_check_holds_the_message(archive, mailbox, update, status):
    mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    mailbox.transform = lambda command, answer: (
        ("OK", [*answer[1], update]) if command == "fetch" and mailbox.writable else answer
    )
    assert [found for found, _ in clean(archive, mailbox)[1]] == [status]
    assert bool(mailbox.changes()) is (status == "trashed")


@pytest.mark.parametrize("attribute", [r"\Sent", r"\Junk", r"\Trash"])
def test_inbox_stays_active_when_the_server_marks_it_for_another_use(archive, attribute):
    mailbox = Mailbox()
    mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    mailbox.add("INBOX", mail("reply", in_reply_to="<filed@example.test>"))
    mailbox.attributes["INBOX"] = attribute
    assert clean(archive, mailbox)[1] == [("held", "Linked to a message in Inbox or Drafts")]


def test_changed_uidvalidity_never_moves_the_message_that_has_the_uid_now(archive, mailbox):
    uid = mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    mailbox.validity["Archive"] = "11"
    assert clean(archive, mailbox)[1] == [("held", "IMAP UIDVALIDITY changed; prior identity is unverified")]

    # The folder can also be rebuilt between the checks and the move
    mailbox.validity["Archive"] = "10"

    def rebuild(command, args):
        if command == "select" and args == ("Archive", False):
            mailbox.validity["Archive"] = "11"
            mailbox.folders["Archive"][uid] = (mail("another"), set())

    mailbox.before = rebuild
    result, events = clean(archive, mailbox)
    assert events == [("held", "IMAP UIDVALIDITY changed; prior identity is unverified")]
    assert (result["eligible"], result["held"], result["errors"]) == (0, 1, 0)
    assert mailbox.changes() == []


def test_reused_uid_is_held_by_its_contents(archive, mailbox):
    uid = mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    mailbox.folders["Archive"][uid] = (mail("another"), set())
    assert clean(archive, mailbox)[1] == [("held", "Server contents do not match the owned copy")]
    assert mailbox.changes() == []


def test_message_in_another_folder_is_not_followed(archive, mailbox):
    uid = mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    del mailbox.folders["Archive"][uid]
    mailbox.add("Projects", mail("filed"))
    assert clean(archive, mailbox)[1] == [("held", "Server copy is absent")]
    assert mailbox.changes() == []


@pytest.mark.parametrize("apply", [False, True])
def test_messages_that_are_gone_need_one_listing_of_their_folder(archive, mailbox, apply):
    for number in range(3):
        for folder in ("Archive", "Sent"):
            mailbox.add(folder, mail(f"{folder}-{number}"))
    capture(archive, mailbox)
    for folder in ("Archive", "Sent"):
        mailbox.folders[folder].clear()
    mailbox.add("Archive", mail("other"))
    lists = []

    def count(command, answer):
        if command == "list":
            lists.append(command)
        return answer

    mailbox.transform = count
    result, events = clean(archive, mailbox, apply=apply)
    assert events == [("held", "Server copy is absent")] * 6
    assert (result["checked"], result["held"], result["errors"]) == (6, 6, 0)
    assert lists == ["list"]  # The check of the account needs it
    assert sorted(mailbox.commands, key=lambda command: (command[1], command[0] != "select")) == [
        ("select", "Archive"),
        ("search", "Archive", None, "UID 1:7"),
        ("select", "Sent"),
        ("search", "Sent", None, "UID 1:7"),
    ]


def test_folder_is_listed_again_after_some_minutes(mailbox, monkeypatch):
    """A server can end a connection that is silent while cleanup checks its own copies."""
    message_id = _message_id("Archive", "10", mailbox.add("Archive", mail("gone")))
    mailbox.folders["Archive"].clear()
    now = 1000
    monkeypatch.setattr(imap_cleanup.time, "monotonic", lambda: now)
    provider = connect(mailbox)
    listing = [("select", "Archive"), ("search", "Archive", None, "UID 1:1")]
    assert provider.is_absent(message_id)
    now += 60
    assert provider.is_absent(message_id)
    assert mailbox.commands == listing
    now += 1
    assert provider.is_absent(message_id)
    assert mailbox.commands == listing * 2


@pytest.mark.parametrize(
    "damage",
    [
        "refused",
        "warning",
        "warning on opening",
        "alert",
        "alert on opening",
        "alert in lower case",
        "count",
        "new count",
        "malformed count",
        "UIDVALIDITY",
    ],
)
def test_message_missing_from_a_doubtful_listing_is_looked_up(archive, mailbox, damage):
    """Only the listing of its folder is wrong. A search for the message alone still finds it."""
    mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    respond, open_folder = mailbox.response, mailbox.select

    def is_listing():
        return mailbox.selected == "Archive" and mailbox.commands.count(("select", "Archive")) == 1

    def select(folder, readonly):
        answer = open_folder(folder, readonly)
        if is_listing() and damage != "count":
            mailbox.untagged_responses["EXISTS"] = [b"0"]
            if damage == "alert on opening":
                mailbox.untagged_responses["ALERT"] = [b""]
        return warned(mailbox, answer) if damage == "warning on opening" and is_listing() else answer

    def response(code):
        return (code, [b"9"]) if code == damage == "UIDVALIDITY" and is_listing() else respond(code)

    def search(command, answer):
        if command != "search" or not is_listing():
            return answer
        assert damage != "alert on opening"  # The answer could be longer than the count says
        if damage == "refused":
            raise imaplib.IMAP4.error("NO")
        if damage == "alert":
            mailbox.untagged_responses["ALERT"] = [b""]
        if damage == "alert in lower case":
            mailbox.untagged_responses["OK"] = [b"[alert] Some messages are hidden"]
        if damage in ("new count", "malformed count"):
            mailbox.untagged_responses["EXISTS"].append(b"1" if damage == "new count" else b"")
        return warned(mailbox, ("OK", [b""])) if damage == "warning" else ("OK", [b""])

    mailbox.select, mailbox.response, mailbox.transform = select, response, search
    assert clean(archive, mailbox)[1] == [("trashed", None)]


@pytest.mark.parametrize("limit,listed", [(12, True), (11, False)])
def test_folder_is_not_listed_if_imaplib_could_refuse_the_answer(mailbox, monkeypatch, limit, listed):
    mailbox.folders["Archive"] = {uid: (mail(str(uid)), set()) for uid in (8, 9, 10, 11)}  # The next UID is 12
    assert len(b"* SEARCH\r\n") + imap_cleanup.SEARCH_BYTES <= imaplib._MAXLINE
    monkeypatch.setattr(imap_cleanup, "SEARCH_BYTES", limit)
    provider = connect(mailbox)
    assert provider.is_absent(_message_id("Archive", "10", 7)) is listed
    assert mailbox.commands == [("select", "Archive")] + [("search", "Archive", None, "UID 1:11")] * listed


@pytest.mark.parametrize("next_uid", [True, False])
def test_message_that_arrived_after_the_listing_is_looked_up(archive, mailbox, monkeypatch, next_uid):
    """The index is read in batches, so a later one can have mail that was downloaded during the run."""
    uid = mailbox.add("Archive", mail("gone"))
    capture(archive, mailbox)
    del mailbox.folders["Archive"][uid]
    if not next_uid:
        open_folder = mailbox.select

        def select(folder, readonly):
            answer = open_folder(folder, readonly)
            del mailbox.untagged_responses["UIDNEXT"]
            return answer

        mailbox.select = select

    def candidates(*args, **kwargs):
        first = list(iter_candidate_ids(*args, **kwargs))
        yield from first
        mailbox.add("Archive", mail("new"))
        capture(archive, mailbox)
        yield from (email_id for email_id in iter_candidate_ids(*args, **kwargs) if email_id not in first)

    monkeypatch.setattr(cleanup, "iter_candidate_ids", candidates)
    assert clean(archive, mailbox)[1] == [("held", "Server copy is absent"), ("trashed", None)]


def test_copies_and_shared_message_ids_are_judged_one_by_one(archive, mailbox):
    copy, namesake = mail("same"), mail("namesake", message_id="<same@example.test>")
    mailbox.add("Archive", copy)
    mailbox.add("Archive", namesake)
    capture(archive, mailbox)
    mailbox.add("Projects", copy)
    inbox = mailbox.add("INBOX", copy)
    assert {status for status, _ in clean(archive, mailbox)[1]} == {"held"}
    del mailbox.folders["INBOX"][inbox]
    assert clean(archive, mailbox)[0]["trashed"] == len(owned_rows(archive)) == 2
    assert mailbox.contents() | {"Trash": None} == {
        "INBOX": [],
        "Drafts": [],
        "Sent": [],
        "Archive": [],
        "Projects": [copy],
        "Trash": None,
    }
    assert sorted(mailbox.contents()["Trash"]) == sorted([copy, namesake])


@pytest.mark.parametrize("command", ["capability", "list", "select", "search", "fetch"])
def test_connection_lost_while_checking_stops_the_run(archive, command):
    mailbox = Mailbox()
    for name in ("one", "two"):
        mailbox.add("Archive", mail(name))
    capture(archive, mailbox)

    def lose(*args, **kwargs):
        raise ConnectionLost("The connection to the mail server ended")

    setattr(mailbox, "_" + command if command in {"search", "fetch"} else command, lose)
    assert clean(archive, mailbox)[1] == [("error", "The connection to the mail server ended")]


@pytest.mark.parametrize("command", ["copy", "store", "expunge"])
@pytest.mark.parametrize("moment", ["before", "after"])
def test_lost_connection_never_loses_the_message(archive, command, moment):
    mailbox = Mailbox(COPY)
    messages = {mailbox.add("Archive", mail(name)): mail(name) for name in ("one", "two")}
    capture(archive, mailbox)

    def lose(current, args):
        if current == command:
            raise ConnectionLost("The connection to the mail server ended")

    setattr(mailbox, moment, lose)
    result, events = clean(archive, mailbox)
    assert events == [("uncertain", "The connection to the mail server ended")]  # The next message is not tried
    assert (result["trashed"], result["errors"]) == (0, 1)
    uid = int(mailbox.changes()[0][2])
    interrupted = messages.pop(uid)
    contents = mailbox.contents()
    assert set(contents["Archive"] + contents["Trash"]) == {interrupted, *messages.values()}

    setattr(mailbox, moment, lambda current, args: None)
    result, events = clean(archive, mailbox)
    moved = (command, moment) == ("expunge", "after")
    # Marked as deleted, the original waits for a mail program to erase it
    marked = (command, moment) in {("store", "after"), ("expunge", "before")}
    assert result["trashed"] == (1 if moved or marked else 2)
    contents = mailbox.contents()
    assert set(contents["Trash"]) == {interrupted, *messages.values()}
    assert contents["Archive"] == ([interrupted] if marked else [])


@pytest.mark.parametrize(
    "command,status,reason",
    [
        ("move", "uncertain", "refused the move"),
        ("copy", "uncertain", "refused the copy"),
        ("store", "denied", "did not remove the original"),
        ("expunge", "denied", "only marked as deleted"),
    ],
)
def test_refused_command_is_not_reported_as_a_move(archive, command, status, reason):
    mailbox = Mailbox(MOVE if command == "move" else COPY)
    messages = [mail("one"), mail("two")]
    for raw in messages:
        mailbox.add("Archive", raw)
    capture(archive, mailbox)
    setattr(mailbox, "_" + command, lambda *args: ("NO", [b"refused"]))
    result, events = clean(archive, mailbox)
    # Once a copy was made, going on would add a copy of every message to Trash
    tried = 1 if status == "denied" else 2
    assert (len(events), result["trashed"], result["errors"]) == (tried, 0, tried)
    assert all(event[0] == status and reason in event[1] for event in events)
    assert mailbox.contents()["Archive"] == messages
    assert len(mailbox.contents()["Trash"]) == (1 if status == "denied" else 0)
    assert mailbox.changes()[-1][0] == command


@pytest.mark.parametrize("command", ["move", "copy", "store", "expunge"])
def test_rejected_command_stops_the_run(archive, command):
    mailbox = Mailbox(MOVE if command == "move" else COPY)
    for name in ("one", "two"):
        mailbox.add("Archive", mail(name))
    capture(archive, mailbox)

    def reject(*args):
        raise imaplib.IMAP4.error("BAD command")

    setattr(mailbox, "_" + command, reject)
    reason = "The IMAP server rejected a cleanup command; recheck before retrying"
    assert clean(archive, mailbox)[1] == [("denied", reason)]


def test_message_that_vanishes_before_the_move_is_not_reported_as_moved(archive, mailbox):
    uid = mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    mailbox.copied = f"10 {uid} 9".encode()  # Left from an earlier command

    def vanish(command, args):
        if command in CHANGES:
            mailbox.folders["Archive"].pop(uid, None)

    mailbox.before = vanish
    result, [(status, reason)] = clean(archive, mailbox)
    assert (status, result["trashed"], result["errors"]) in {("uncertain", 0, 1), ("denied", 0, 1)}
    assert "did not confirm" in reason
    assert mailbox.contents()["Trash"] == []


@pytest.mark.parametrize("command,status", [("move", "OK"), ("move", "NO"), ("expunge", "OK")])
@pytest.mark.parametrize("change", [None, "rebuilt folder", "failed select", "failed search", "search warning"])
def test_original_that_can_still_be_in_its_folder_stops_the_run(archive, command, status, change):
    mailbox = Mailbox(MOVE if command == "move" else COPY)
    messages = [mail("one"), mail("two")]
    for raw in messages:
        mailbox.add("Archive", raw)
    capture(archive, mailbox)

    def keep(uid, *folder):
        if folder:
            mailbox._copy(uid, *folder)
        if change == "rebuilt folder":  # The UID proves nothing
            mailbox.folders["Archive"].pop(int(uid))
            mailbox.validity["Archive"] = "11"
        elif change == "failed select":
            mailbox.select = lambda folder, readonly: ("NO", [b"unavailable"])
        elif change == "failed search":
            mailbox._search = lambda *args: ("NO", [b"unavailable"])
        elif change == "search warning":
            mailbox.transform = lambda command, answer: (
                warned(mailbox, ("OK", [b""])) if command == "search" else answer
            )
        return status, [None]

    setattr(mailbox, "_" + command, keep)
    result, events = clean(archive, mailbox)
    assert events == [("denied", "The message was copied to Trash, but it can still be in its folder")]
    assert (result["trashed"], result["errors"]) == (0, 1)
    assert len(mailbox.contents()["Trash"]) == 1


@pytest.mark.parametrize("copied", ["10 {uid} 9", "10 {uid}:{uid} 9:9", "10 {uid} 9] Done [took 0.1 s"])
def test_every_form_of_the_reported_copy_is_accepted(archive, mailbox, copied):
    mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)

    def answer(command, args):
        if command in {"copy", "move"}:
            mailbox.copied = copied.format(uid=args[0]).encode()

    mailbox.after = answer
    assert clean(archive, mailbox)[1] == [("trashed", None)]


@pytest.mark.parametrize("copied", [None, "10 7 8", "10 1:2 8:9", "10 {uid} 8:9", "10 {uid}", "0 {uid} 0", "malformed"])
def test_original_stays_without_proof_of_the_copy(archive, copied):
    mailbox = Mailbox(COPY)
    mailbox.add("Archive", mail("filed"))
    mailbox.add("Archive", mail("next"))
    capture(archive, mailbox)

    def answer(command, args):
        if command == "copy":
            mailbox.copied = copied and copied.format(uid=args[0]).encode()

    mailbox.after = answer
    [(status, reason)] = clean(archive, mailbox)[1]
    assert status == "denied"
    assert "did not confirm the copy" in reason
    assert [command[0] for command in mailbox.changes()] == ["copy"]
    assert mailbox.folders["Archive"][1] == (mail("filed"), set())


@pytest.mark.parametrize(
    "attributes,features,reason",
    [
        ({}, "IMAP4rev1 MOVE", "does not list UIDPLUS"),
        ({"Trash": ""}, MOVE, "it marks 0"),  # A folder that is only called Trash
        ({"Bin": r"\Trash"}, MOVE, "it marks 2"),
        ({"Trash": r"\Trash \All"}, MOVE, "it marks 0"),
        ({"Drafts": r"\Archive", "INBOX": r"\Noselect"}, MOVE, "shows no Inbox"),
        ({"Drafts": r"\Noselect"}, MOVE, "shows no Drafts"),
    ],
)
def test_server_that_cannot_move_safely_stops_the_run(archive, attributes, features, reason):
    mailbox = Mailbox()
    mailbox.add("Archive", mail("one"))
    mailbox.add("Archive", mail("two"))
    capture(archive, mailbox)
    mailbox.features = features
    for name, flags in attributes.items():
        mailbox.folders.setdefault(name, {})
        mailbox.attributes[name] = flags
        mailbox.validity[name] = "10"
    with pytest.raises(LiveLookupError, match=reason):
        connect(mailbox).verify_cleanup_account()
    result, events = clean(archive, mailbox)
    assert (result["checked"], result["errors"], result["trashed"]) == (1, 1, 0)
    assert mailbox.changes() == []


@pytest.mark.parametrize("folder,attribute", [("Everything", r"\All"), ("Starred", r"\Flagged")])
def test_folder_that_only_shows_other_folders_is_held(archive, folder, attribute):
    mailbox = Mailbox()
    mailbox.add(folder, mail("filed"))
    capture(archive, mailbox)
    mailbox.attributes[folder] = attribute
    assert clean(archive, mailbox)[1] == [("held", "The folder shows messages of other folders")]
    assert mailbox.changes() == []


def test_folder_without_write_access_is_held(archive, mailbox):
    mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    mailbox.read_only.add("Archive")
    assert clean(archive, mailbox)[1] == [("held", "The IMAP server does not allow changes in this folder")]
    assert mailbox.changes() == []


@pytest.mark.parametrize("change", ["draft", "gone"])
def test_message_that_changes_just_before_the_move_is_held(archive, mailbox, change):
    uid = mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)

    def interfere(command, args):
        if command == "select" and args == ("Archive", False):
            if change == "draft":
                mailbox.folders["Archive"][uid][1].add(r"\Draft")
            else:
                del mailbox.folders["Archive"][uid]

    mailbox.before = interfere
    assert clean(archive, mailbox)[1][0][0] == "held"
    assert mailbox.changes() == []


def test_source_without_permission_can_only_be_previewed(archive, mailbox):
    mailbox.add("Archive", mail("one"))
    mailbox.add("Archive", mail("two"))
    capture(archive, mailbox)
    assert clean(archive, mailbox, apply=False, allow_cleanup=False)[0]["eligible"] == 2
    assert clean(archive, mailbox, allow_cleanup=False)[1] == [("denied", "Cleanup is not allowed for this source")]
    assert mailbox.changes() == []


def test_gmail_under_another_host_name_is_refused(mailbox):
    mailbox.features += " X-GM-EXT-1"
    provider = connect(mailbox)
    with pytest.raises(LiveLookupError, match="needs host: imap.gmail.com"):
        provider.verify_cleanup_account()
    assert not provider.check_thread_protection(_message_id("Archive", "10", 1)).allows_cleanup
    assert provider.trash_message(_message_id("Archive", "10", 1), None).status == "held"
    assert mailbox.commands == []


@pytest.fixture
def older(archive, mailbox):
    """A copy that an older version saved with only its folder and UID."""
    raw = mail("older")
    uid = mailbox.add("Archive", raw)
    provider = connect(mailbox)
    return save_legacy(archive, provider, f"Archive:{uid}", labels=("Archive",), raw=raw)


def prepare(archive, mailbox, **options):
    provider = connect(mailbox, **options)
    events = []
    result = prepare_cleanup(
        archive.archive_dir,
        source(provider),
        provider,
        report=lambda email_id, status, reason, summary: events.append((status, reason)),
    )
    assert mailbox.changes() == []
    return result, events


def test_older_copy_is_confirmed_in_its_sidecar_and_then_moved(archive, mailbox, older):
    _, path = older
    assert clean(archive, mailbox)[1][0][0] == "held"
    before = files(archive.archive_dir)
    assert prepare(archive, mailbox) == (
        {"checked": 1, "confirmed": 1, "ready": 0, "held": 0, "errors": 0, "interrupted": False},
        [("confirmed", None)],
    )
    after = files(archive.archive_dir)
    name = str(sidecar.sidecar_path(path).relative_to(archive.archive_dir))
    assert {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)} == {name}
    assert sidecar.read_metadata(path)["confirmed"]["provider_id"] == _message_id("Archive", "10", 1)
    assert prepare(archive, mailbox)[0]["ready"] == 1

    mailbox.add("INBOX", mail("reply", in_reply_to="<older@example.test>"))
    assert clean(archive, mailbox)[1] == [("held", "Linked to a message in Inbox or Drafts")]
    mailbox.folders["INBOX"].clear()
    assert clean(archive, mailbox)[1] == [("trashed", None)]


@pytest.mark.parametrize("update", [rb"1 (FLAGS (\Seen))", rb"2 (UID 9 FLAGS (\Seen))"])
def test_flag_update_does_not_keep_an_older_copy_unconfirmed(archive, mailbox, older, update):
    mailbox.transform = lambda command, answer: (
        (answer[0], [update, *answer[1], update]) if command == "fetch" else answer
    )
    assert prepare(archive, mailbox)[1] == [("confirmed", None)]
    assert clean(archive, mailbox)[1] == [("trashed", None)]


@pytest.mark.parametrize(
    "field,value",
    [
        ("source_name", "other"),
        ("content_hash", "0" * 64),
        ("provider_id", "Archive:1"),
        ("provider_id", None),
        ("both IDs", "Archive:1"),
    ],
)
def test_wrong_confirmation_is_refused_and_can_be_replaced(archive, mailbox, older, field, value):
    assert prepare(archive, mailbox)[0]["confirmed"] == 1
    metadata = sidecar.read_metadata(older[1])
    for name in ("provider_id", "identity") if field == "both IDs" else (field,):
        metadata["confirmed"][name] = value
    sidecar.write_metadata(older[1], metadata)
    assert clean(archive, mailbox)[1][0][0] == "held"
    assert prepare(archive, mailbox)[0]["confirmed"] == 1
    assert clean(archive, mailbox)[1] == [("trashed", None)]


def test_confirmation_is_not_valid_in_a_rebuilt_folder(archive, mailbox, older):
    assert prepare(archive, mailbox)[0]["confirmed"] == 1
    mailbox.validity["Archive"] = "11"
    assert clean(archive, mailbox)[1] == [("held", "IMAP UIDVALIDITY changed; prior identity is unverified")]
    assert mailbox.changes() == []


@pytest.mark.parametrize("change", ["contents", "folder", "message", "active", "label"])
def test_older_copy_that_the_server_does_not_confirm_stays_held(archive, mailbox, older, change):
    _, path = older
    reason = "Server copy is absent"
    if change == "contents":
        mailbox.folders["Archive"][1] = (mail("another"), set())
        reason = "Server contents do not match the owned copy"
    elif change == "folder":
        for table in (mailbox.folders, mailbox.attributes, mailbox.validity):
            del table["Archive"]
    elif change == "message":
        del mailbox.folders["Archive"][1]
    elif change == "active":
        mailbox.folders["Archive"][1][1].add(r"\Draft")
        reason = "Server message is Active, discarded, or unconfirmed"
    else:
        assert archive.set_local_labels(older[0], ["Mine"])
        reason = "Labels only on the server: Archive"
    before = files(archive.archive_dir)
    assert prepare(archive, mailbox)[1] == [("held", reason)]
    assert files(archive.archive_dir) == before


def test_saved_uidvalidity_must_still_be_current(archive, mailbox):
    raw = mail("older")
    mailbox.add("Archive", raw)
    for number, validity in enumerate(("10", "9")):
        save_legacy(archive, connect(mailbox), f"Archive:1@{validity}", labels=("Archive",), raw=raw + b" " * number)
    result, events = prepare(archive, mailbox)
    assert (result["confirmed"], result["held"], result["errors"]) == (1, 1, 0)
    assert ("held", "IMAP UIDVALIDITY changed; prior identity is unverified") in events


def test_copies_from_rebuilt_folders_do_not_stop_the_preparation(archive, mailbox, monkeypatch):
    monkeypatch.setattr(ImapProvider, "live_batch_size", 1)
    raw = mail("older")
    mailbox.add("Archive", raw)
    for number, validity in enumerate(("8", "9", "10")):
        save_legacy(archive, connect(mailbox), f"Archive:1@{validity}", labels=("Archive",), raw=raw + b" " * number)
    result, _ = prepare(archive, mailbox)
    assert (result["checked"], result["errors"]) == (3, 0)


@pytest.mark.parametrize("command", ["list", "select"])
def test_command_that_the_server_rejects_is_reported_by_the_preparation(archive, mailbox, older, command):
    provider = connect(mailbox)
    provider.verify_cleanup_account()

    def reject(*args, **kwargs):
        raise imaplib.IMAP4.error("BAD command")

    provider.verify_cleanup_account = lambda: setattr(mailbox, command, reject)
    result = prepare_cleanup(archive.archive_dir, source(provider), provider)
    assert (result["confirmed"], result["errors"]) == (0, 1)


def refile(mailbox, folder="Projects", *, source="Archive"):
    """Move the only message of a folder, as another mail program does."""
    ((old, (raw, flags)),) = mailbox.folders[source].items()
    uid = mailbox.add(folder, raw, *flags)
    del mailbox.folders[source][old]
    return uid


@pytest.fixture(params=["older", "captured", "confirmed"])
def owned(request, archive, mailbox):
    """A copy from the Archive folder: without proof, with a complete capture, or confirmed later."""
    if request.param == "captured":
        mailbox.add("Archive", mail("older"))
        capture(archive, mailbox)
    else:
        request.getfixturevalue("older")
        if request.param == "confirmed":
            assert prepare(archive, mailbox)[1] == [("confirmed", None)]
    ((_, filename),) = owned_rows(archive)
    return archive.archive_dir / filename


@pytest.mark.parametrize("change", ["move", "rename"])
def test_moved_message_is_confirmed_at_its_new_place_and_then_cleaned_up(archive, mailbox, owned, change):
    if change == "rename":
        (uid,) = mailbox.folders["Archive"]
        for table in (mailbox.folders, mailbox.attributes, mailbox.validity):
            table["Projects"] = table.pop("Archive")
    else:
        uid = refile(mailbox)
    assert clean(archive, mailbox)[1][0][0] == "held"
    before, metadata = files(archive.archive_dir), sidecar.read_metadata(owned)

    assert prepare(archive, mailbox)[1] == [("confirmed", "Moved to Projects")]

    after = files(archive.archive_dir)
    name = str(sidecar.sidecar_path(owned).relative_to(archive.archive_dir))
    assert {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)} == {name}
    current = sidecar.read_metadata(owned)
    assert current.pop("confirmed")["provider_id"] == _message_id("Projects", "10", uid)
    metadata.pop("confirmed", None)
    assert current == metadata
    assert current["labels"] == ["Archive"]

    cmd_rebuild(archive, force=True)
    assert prepare(archive, mailbox)[1] == [("ready", None)]
    mailbox.add("INBOX", mail("reply", in_reply_to="<older@example.test>"))
    assert clean(archive, mailbox)[1] == [("held", "Linked to a message in Inbox or Drafts")]
    mailbox.folders["INBOX"].clear()
    assert clean(archive, mailbox)[1] == [("trashed", None)]
    mailbox.commands.clear()
    assert prepare(archive, mailbox)[1] == [("ready", None)]


def test_new_place_of_a_capture_is_known_to_an_index_made_from_the_files(archive, mailbox):
    mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    refile(mailbox)
    assert prepare(archive, mailbox)[1] == [("confirmed", "Moved to Projects")]
    archive.db.db_path.unlink()
    restored = EmailArchive(archive.archive_dir)
    assert restored.scan_archive()["imported_count"] == 1
    assert clean(restored, mailbox)[1] == [("trashed", None)]


def test_message_that_moves_again_is_confirmed_again(archive, mailbox, owned):
    refile(mailbox)
    prepare(archive, mailbox)
    first = sidecar.read_metadata(owned)["confirmed"]
    refile(mailbox, "Work", source="Projects")
    assert clean(archive, mailbox)[1] == [("held", "Server copy is absent")]
    assert prepare(archive, mailbox)[1] == [("confirmed", "Moved to Work")]
    assert sidecar.read_metadata(owned)["confirmed"]["moved_from"] == first["moved_from"]
    refile(mailbox, source="Work")
    refile(mailbox, "Archive", source="Projects")
    assert prepare(archive, mailbox)[1] == [("confirmed", "Moved to Archive")]
    assert clean(archive, mailbox)[1] == [("trashed", None)]


ABSENT = "Server copy is absent"
UNREAD = "these folders could not be fully searched: "
MISSED = "Messages that were moved can be missed, because " + UNREAD
UNREADABLE = ("error", "The server could not return a message with the same headers")
ACTIVE = "Server message is Active, discarded, or unconfirmed"


@pytest.mark.parametrize(
    "change,reason",
    [
        ("trashed", ABSENT),
        ("junk", ABSENT),
        ("same Message-ID", ABSENT),
        ("two folders", ABSENT + ", and other folders have 2 copies: Projects, Work"),
        ("twice in a folder", ABSENT + ", and other folders have 2 copies: Projects, Projects"),
        ("also in Inbox", ABSENT + ", and other folders have 2 copies: INBOX, Projects"),
        ("back in Inbox", ACTIVE),
        ("draft", ACTIVE),
        ("excluded", "Moved to a folder that the source excludes: Projects"),
    ],
)
def test_message_without_one_finished_copy_elsewhere_stays(archive, mailbox, owned, change, reason):
    raw = mail("older")
    mailbox.folders["Archive"].clear()
    mailbox.add("Work", mail("other"))
    options = {}
    places = {
        "trashed": ["Trash"],
        "junk": ["Junk"],
        "two folders": ["Projects", "Work"],
        "twice in a folder": ["Projects", "Projects"],
        "also in Inbox": ["INBOX", "Projects"],
        "back in Inbox": ["INBOX"],
        "draft": ["Drafts"],
        "excluded": ["Projects"],
    }
    for folder in places.get(change, []):
        mailbox.add(folder, raw)
    if change == "junk":
        mailbox.attributes["Junk"] = r"\Junk"
    elif change == "same Message-ID":
        mailbox.add("Projects", raw + b" changed")
    elif change == "excluded":
        options["exclude_folders"] = ["Projects"]
    before = files(archive.archive_dir)
    proven = "confirmed" in sidecar.read_metadata(owned) or "capture" in sidecar.read_metadata(owned)
    # Cleanup itself moves proven copies to Trash, so their absence is no news
    expected = ("ready", None) if proven and reason == ABSENT else ("held", reason)
    assert prepare(archive, mailbox, **options)[1] == [expected]
    assert files(archive.archive_dir) == before
    assert clean(archive, mailbox)[1][0][0] == "held"
    assert mailbox.changes() == []


@pytest.mark.parametrize("command", ["select", "search", "fetch headers", "fetch message"])
def test_folder_that_cannot_be_read_is_named_while_a_second_copy_could_be_there(archive, mailbox, owned, command):
    refile(mailbox)
    mailbox.add("Work", mail("older"))

    def fail(current, args):
        folder = args[0] if current == "select" else mailbox.selected
        kind = f"fetch {'headers' if 'HEADER' in args[1] else 'message'}" if current == "fetch" else current
        if folder == "Work" and kind == command:
            raise imaplib.IMAP4.error("NO")

    mailbox.before = fail
    before = files(archive.archive_dir)
    assert prepare(archive, mailbox)[1] == (
        [UNREADABLE]
        if command == "fetch message"
        else [("held", f"{ABSENT}, and {UNREAD}Work"), ("error", MISSED + "Work")]
    )
    assert files(archive.archive_dir) == before


@pytest.mark.parametrize("change", ["refused", "incomplete", "erased", "message moves", "folder is renamed"])
def test_moved_message_that_can_be_in_an_unread_folder_is_an_error(archive, mailbox, owned, change):
    """An absent message with a proof is normally no news, because cleanup itself moves these."""
    moved = refile(mailbox)
    other = mailbox.add("Projects", mail("other"))

    def before(command, args):
        if command == "select" and args[0] == "Projects" and change == "refused":
            raise imaplib.IMAP4.error("NO")
        if command == "search" and mailbox.selected == "Projects" and change == "erased":
            mailbox.untagged_responses["EXPUNGE"] = [b"1"]
        if command == "fetch" and mailbox.selected == "Projects" and "BODY.PEEK[]" in args[1]:
            if change == "message moves":
                mailbox.add("Sent", mailbox.folders["Projects"].pop(moved)[0])

    def after(command, args):
        if command == "fetch" and mailbox.selected == "Projects" and "HEADER" in args[1]:
            if change == "folder is renamed":
                mailbox.folders["Renamed"] = mailbox.folders["Projects"]
                mailbox.folders["Projects"] = {}
                mailbox.validity["Projects"] = "11"

    mailbox.before, mailbox.after = before, after
    if change == "incomplete":
        mailbox.transform = lambda command, answer: (
            ("OK", [str(other).encode()]) if command == "search" and mailbox.selected == "Projects" else answer
        )
    metadata = sidecar.read_metadata(owned)
    proven = "confirmed" in metadata or "capture" in metadata
    expected = ("ready", None) if proven else ("held", f"{ABSENT}, and {UNREAD}Projects")
    result, events = prepare(archive, mailbox)
    if change in {"message moves", "folder is renamed"}:  # After the listing
        assert events == [UNREADABLE]
    else:
        assert events == [expected, ("error", MISSED + "Projects")]
    assert (result["checked"], result["errors"]) == (1, 1)
    assert sidecar.read_metadata(owned) == metadata


def test_original_folder_that_cannot_be_read_is_an_error(archive, mailbox, owned):
    refile(mailbox)

    def refuse(command, args):
        if command == "select" and args[0] == "Archive":
            raise imaplib.IMAP4.error("NO")

    mailbox.before = refuse
    metadata = sidecar.read_metadata(owned)
    proven = "confirmed" in metadata or "capture" in metadata
    assert prepare(archive, mailbox)[1] == (
        [("ready", None), ("error", MISSED + "Archive")]
        if proven
        else [("error", "The server could not return this message")]
    )


@pytest.mark.parametrize("number", [1, 2])
def test_folder_list_with_a_warning_stops_the_preparation(archive, mailbox, owned, number):
    """The first list is for the check of the account. The search reads a new one, because folders can change."""
    refile(mailbox)
    lists = []

    def warn(command, answer):
        if command == "list":
            lists.append(command)
            if len(lists) >= number:
                return warned(mailbox, answer)
        return answer

    mailbox.transform = warn
    reason = "The IMAP server gave a warning with the folder list, so a folder can be missing"
    assert prepare(archive, mailbox)[1] == [("error", reason)]


@pytest.mark.parametrize("damage", ["refused list", "warning", "count"])
def test_bad_answer_during_the_search_is_reported(archive, mailbox, damage):
    mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    refile(mailbox)
    lists = []

    def change(command, answer):
        if command == "list":
            lists.append(command)
            if damage == "refused list" and len(lists) == 2:
                raise imaplib.IMAP4.error("BAD command")
        if command == "fetch" and damage == "warning" and mailbox.selected == "Projects":
            return warned(mailbox, answer)
        return answer

    respond = mailbox.response
    broken = damage == "count"
    mailbox.transform = change
    mailbox.response = lambda code: (
        (code, [b"many"]) if broken and code == "EXISTS" and mailbox.selected == "Projects" else respond(code)
    )
    assert prepare(archive, mailbox)[1] == (
        [("error", "The IMAP server refused the folder list")]
        if damage == "refused list"
        else [("ready", None), ("error", MISSED + "Projects")]
    )


def test_second_copy_that_moves_while_its_folder_is_listed_is_found(archive, mailbox, owned):
    """It goes to a folder that was listed before, so all of them have to be listed again."""
    refile(mailbox)
    copy = mailbox.add("Work", mail("older"))

    def move(command, args):
        if command == "fetch" and mailbox.selected == "Work" and mailbox.folders["Work"]:
            mailbox.add("Sent", mailbox.folders["Work"].pop(copy)[0])

    mailbox.before = move
    assert prepare(archive, mailbox)[1] == [("held", ABSENT + ", and other folders have 2 copies: Projects, Sent")]


def test_folder_that_appears_during_the_run_is_searched(archive, mailbox, owned):
    provider = connect(mailbox)
    provider.verify_cleanup_account()
    provider.verify_cleanup_account = lambda: refile(mailbox, "New")
    assert prepare_cleanup(archive.archive_dir, source(provider), provider)["confirmed"] == 1


def test_folder_that_is_only_named_all_mail_is_searched(archive, mailbox, owned):
    refile(mailbox, "All Mail")
    assert prepare(archive, mailbox)[1] == [("confirmed", "Moved to All Mail")]
    assert clean(archive, mailbox)[1] == [("held", "The folder shows messages of other folders")]
    mailbox.add("Projects", mail("older"))
    refile(mailbox, "Work", source="All Mail")
    mailbox.add("All Mail", mail("older"))
    assert prepare(archive, mailbox)[1] == [
        ("held", ABSENT + ", and other folders have 3 copies: All Mail, Projects, Work")
    ]


def test_message_erased_while_its_folder_is_listed_does_not_keep_the_others_from_being_found(archive, mailbox, owned):
    refile(mailbox)
    erased = mailbox.add("Projects", mail("other"))

    def erase(command, args):
        if command == "fetch" and "HEADER" in args[1] and mailbox.selected == "Projects":
            mailbox.folders["Projects"].pop(erased, None)

    mailbox.before = erase
    assert prepare(archive, mailbox)[1] == [("confirmed", "Moved to Projects")]


def test_folder_that_is_excluded_after_the_confirmation_holds_the_message(archive, mailbox, owned):
    refile(mailbox)
    assert prepare(archive, mailbox)[1] == [("confirmed", "Moved to Projects")]
    reason = "Moved to a folder that the source excludes: Projects"
    assert clean(archive, mailbox, exclude_folders=["Projects"])[1] == [("held", reason)]
    assert mailbox.changes() == []


@pytest.fixture
def run_command(archive, mailbox, monkeypatch, capsys):
    """Run a command with the real connection function, a config and this server; return what it prints."""

    def run(*args, **settings):
        secret = {"auth": {"secret_ref": "keychain:imap-password/reader@example.test"}}
        config = {**source(connect(mailbox)), **secret, "allow_cleanup": True, **settings}
        monkeypatch.setattr(
            cli, "load_config", lambda *_: {"archive_root": str(archive.archive_dir), "sources": [config]}
        )
        monkeypatch.setattr(cli, "KeychainStorage", MagicMock())
        monkeypatch.setattr(ImapProvider, "authenticate", lambda provider: setattr(provider, "_conn", mailbox))
        monkeypatch.setattr(ImapProvider, "close", lambda provider: None)
        monkeypatch.setattr("sys.argv", ["ownmail", *args, "--source", "mail"])
        cli.main()
        return capsys.readouterr().out

    return run


def test_commands_hold_a_moved_message_in_an_excluded_folder(mailbox, owned, run_command):
    refile(mailbox)
    excluded = {"exclude_folders": ["Projects"]}
    reason = "Moved to a folder that the source excludes: Projects"
    assert reason in run_command("prepare-cleanup", **excluded)
    assert "Moved to Projects" in run_command("prepare-cleanup")
    assert reason in run_command("cleanup", "--apply", **excluded)
    assert mailbox.changes() == []


@pytest.mark.parametrize(
    "folder,entry",
    [("R&-D", "R&D"), ("R&-D", "R&-D"), ("B&APw-ro", "Büro"), ("&vPStAA-/2024", "보관/2024"), ("2024", 2024)],
)
def test_excluded_folder_is_matched_by_the_name_that_people_see(mailbox, owned, run_command, folder, entry):
    refile(mailbox, folder)
    reason = "Moved to a folder that the source excludes"
    assert reason in run_command("prepare-cleanup", exclude_folders=[entry])
    assert reason not in run_command("prepare-cleanup")
    assert reason in run_command("cleanup", "--apply", exclude_folders=[entry])
    assert mailbox.changes() == []


def test_commands_see_a_linked_message_in_an_excluded_folder(archive, mailbox, run_command):
    mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    mailbox.add("Drafts", mail("reply", in_reply_to="<filed@example.test>"))
    assert "Linked to a message in Inbox or Drafts" in run_command("cleanup", "--apply", exclude_folders=["Drafts"])
    assert mailbox.changes() == []


def test_folder_that_shows_mail_of_other_folders_adds_no_second_copy(archive, mailbox, owned):
    refile(mailbox)
    for folder, attribute in (("Everything", r"\All"), ("Starred", r"\Flagged")):
        mailbox.add(folder, mail("older"))
        mailbox.attributes[folder] = attribute
    assert prepare(archive, mailbox)[1] == [("confirmed", "Moved to Projects")]


def test_moved_message_needs_the_folder_it_was_saved_from_as_a_label(archive, mailbox, older):
    refile(mailbox)
    assert archive.set_local_labels(older[0], ["Projects"])
    assert prepare(archive, mailbox)[1] == [("held", "The folder it was saved from is not a label: Archive")]
    assert archive.set_local_labels(older[0], ["Archive", "Mine"])
    assert prepare(archive, mailbox)[1] == [("confirmed", "Moved to Projects")]
    assert sidecar.read_metadata(older[1])["labels"] == ["Archive", "Mine"]


def test_capture_in_a_rebuilt_folder_is_not_taken_for_a_moved_one(archive, mailbox):
    mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    refile(mailbox)
    mailbox.validity["Archive"] = "11"
    assert prepare(archive, mailbox)[1] == [("ready", None)]


@pytest.mark.parametrize("unfolds", [False, True])
@pytest.mark.parametrize("name", ["message_id", "references", "date"])
def test_moved_message_with_a_header_on_two_lines_is_found(archive, mailbox, name, unfolds):
    value = "Mon, 01 Jan 2024\r\n 12:00:00 +0000" if name == "date" else "\r\n <one@example.test>"
    mailbox.add("Archive", mail("filed", **{name: value}))
    capture(archive, mailbox)
    refile(mailbox)

    def unfold(command, answer):
        if command != "fetch" or "HEADER" not in str(answer[1]):
            return answer
        [(metadata, raw), end] = answer[1]
        raw = raw.replace(b"\r\n ", b" ")
        return "OK", [(re.sub(rb"\{.*", b"{%d}" % len(raw), metadata), raw), end]

    if unfolds:
        mailbox.transform = unfold
    assert prepare(archive, mailbox)[1] == [("confirmed", "Moved to Projects")]


@pytest.mark.parametrize("headers", [{}, {"date": "Tue, 02 Jan 2024 12:00:00 +0000"}])
def test_moved_message_without_a_message_id_is_found_by_its_contents(archive, mailbox, headers):
    raw = mail("older", message_id=None)
    save_legacy(archive, connect(mailbox), "Archive:1", labels=("Archive",), raw=raw)
    mailbox.add("Projects", mail("another", message_id=None, **headers))
    mailbox.add("Work", raw)
    assert prepare(archive, mailbox)[1] == [("confirmed", "Moved to Work")]
    read = [command for command in mailbox.commands if command[0] == "fetch" and "BODY.PEEK[]" in command[3]]
    assert [folder for _, folder, *_ in read] == (["Work"] if headers else ["Projects", "Work"])


def test_messages_with_equal_headers_are_read_in_batches(archive, mailbox, monkeypatch):
    monkeypatch.setattr(ImapProvider, "live_batch_size", 2)
    for number in range(3):
        raw = mail("same", message_id=None) + b" %d" % number
        save_legacy(archive, connect(mailbox), f"Archive:{number + 1}", labels=("Archive",), raw=raw)
    for number in range(5):
        mailbox.add("Projects", mail("same", message_id=None) + b" %d" % number)
    assert prepare(archive, mailbox)[1] == [("confirmed", "Moved to Projects")] * 3
    read = [command[2].split(",") for command in mailbox.commands if "BODY.PEEK[]" in command[-1]]
    assert [len(uids) for uids in read] == [2, 2, 1, 1]  # Then only the one that the last copy needs


@pytest.mark.parametrize("name", ["Archive:1", "imap:W10=", _message_id("Sent", "10", 7)])
def test_capture_with_a_damaged_id_does_not_stop_the_others(archive, mailbox, name):
    mailbox.add("Archive", mail("damaged"))
    mailbox.add("Archive", mail("filed"))
    capture(archive, mailbox)
    (path,) = [
        archive.archive_dir / file for _, file in owned_rows(archive) if b"damaged" in files(archive.archive_dir)[file]
    ]
    metadata = sidecar.read_metadata(path)
    metadata["capture"]["provider_id"] = name
    sidecar.write_metadata(path, metadata)
    assert sorted(prepare(archive, mailbox)[1]) == [
        ("held", "Capture metadata does not name one IMAP message"),
        ("ready", None),
    ]


def test_equal_messages_share_their_contents_in_memory(mailbox):
    raw, provider = mail("same"), connect(mailbox)
    for _ in range(provider.live_batch_size + 1):
        mailbox.add("Projects", raw)
    provider.verify_cleanup_account()
    mailbox.transform = lambda command, answer: (
        (answer[0], [(row[0], bytes(bytearray(row[1]))) if isinstance(row, tuple) else row for row in answer[1]])
        if command == "fetch"
        else answer
    )
    [(copies, unread)] = provider.find_copies([raw])
    assert (len(copies), unread) == (provider.live_batch_size + 1, [])
    assert all(copy.raw is raw for copy in copies)


def test_run_stops_when_no_moved_message_can_be_read(archive, mailbox, monkeypatch):
    monkeypatch.setattr(ImapProvider, "live_batch_size", 1)
    for name in ("one", "two"):
        mailbox.add("Archive", mail(name))
    capture(archive, mailbox)
    for uid in list(mailbox.folders["Archive"]):
        mailbox.add("Projects", mailbox.folders["Archive"].pop(uid)[0])

    mailbox.add("Work", mail("other"))

    def refuse(command, args):
        if command == "fetch" and ("BODY.PEEK[]" in args[1] or mailbox.selected == "Work"):
            raise imaplib.IMAP4.error("NO")

    mailbox.before = refuse
    result, events = prepare(archive, mailbox)
    assert events[:2] == [UNREADABLE, ("error", "None of the last messages could be checked")]
    assert [(status, reason.endswith(": Work")) for status, reason in events[2:]] == [("error", True)]
    assert (result["checked"], result["ready"]) == (1, 0)


def test_error_for_an_unreadable_copy_does_not_keep_the_contents_of_its_batch(mailbox):
    raw, provider = mail("one"), connect(mailbox)
    mailbox.add("Projects", raw)
    provider.verify_cleanup_account()

    def refuse(command, args):
        if command == "fetch" and "BODY.PEEK[]" in args[1]:
            raise imaplib.IMAP4.error("NO")

    mailbox.before = refuse
    [([error], unread)] = provider.find_copies([raw])
    assert isinstance(error, LiveLookupError) and unread == []
    assert (error.__traceback__, error.__context__) == (None, None)


def test_many_messages_that_cleanup_moved_do_not_stop_the_preparation(archive, mailbox, monkeypatch):
    monkeypatch.setattr(ImapProvider, "live_batch_size", 1)
    for name in ("one", "two"):
        mailbox.add("Archive", mail(name))
    capture(archive, mailbox)
    assert clean(archive, mailbox)[0]["trashed"] == 2
    mailbox.commands.clear()
    assert prepare(archive, mailbox)[1] == [("ready", None)] * 2


@pytest.mark.parametrize("error", [OSError(28, "No space left on device"), KeyboardInterrupt()])
def test_proofs_that_cannot_be_saved_stop_the_run(archive, mailbox, monkeypatch, error):
    monkeypatch.setattr(ImapProvider, "live_batch_size", 1)
    for name in ("one", "two"):
        mailbox.add("Archive", mail(name))
    capture(archive, mailbox)
    for uid in list(mailbox.folders["Archive"]):
        mailbox.add("Projects", mailbox.folders["Archive"].pop(uid)[0])
    monkeypatch.setattr(sidecar, "write_metadata", MagicMock(side_effect=error))
    result, events = prepare(archive, mailbox)
    stopped = isinstance(error, KeyboardInterrupt)
    assert events == (
        []
        if stopped
        else [
            ("error", "The proof could not be saved: No space left on device"),
            ("error", "None of the last messages could be checked"),
        ]
    )
    assert (result["checked"], result["interrupted"]) == (0 if stopped else 1, stopped)


@pytest.mark.parametrize(
    "field,value",
    [
        ("moved_from", None),
        ("moved_from", "Archive:2"),
        ("source_name", "other"),
        ("content_hash", "0" * 64),
        ("labels_complete", False),
        ("identity", "other"),
        ("provider_id", "Projects:2"),
        ("both IDs", "Projects:2"),
        ("both IDs", ["Projects", "10", 2]),
        ("both IDs", "imap:W10="),
    ],
)
def test_wrong_proof_of_a_new_place_is_refused_and_can_be_replaced(archive, mailbox, owned, field, value):
    refile(mailbox)
    prepare(archive, mailbox)
    metadata = sidecar.read_metadata(owned)
    for name in ("provider_id", "identity") if field == "both IDs" else (field,):
        metadata["confirmed"][name] = value
    if value is None:
        del metadata["confirmed"][field]
    sidecar.write_metadata(owned, metadata)
    assert clean(archive, mailbox)[1][0][0] == "held"
    assert mailbox.changes() == []
    assert prepare(archive, mailbox)[1] == [("confirmed", "Moved to Projects")]
    assert clean(archive, mailbox)[1] == [("trashed", None)]


def test_folders_are_listed_once_for_all_messages_that_moved(archive, mailbox, monkeypatch):
    monkeypatch.setattr(ImapProvider, "live_batch_size", 1)
    for number in range(4):
        raw = mail(f"message-{number}")
        uid = mailbox.add("Archive", raw)
        if number % 2:
            save_legacy(archive, connect(mailbox), f"Archive:{uid}", labels=("Archive",), raw=raw)
    capture(archive, mailbox)
    for uid, (raw, _) in list(mailbox.folders["Archive"].items()):
        mailbox.add("Projects", raw)
        del mailbox.folders["Archive"][uid]
    assert prepare(archive, mailbox)[1] == [("confirmed", "Moved to Projects")] * len(owned_rows(archive))
    fetched = [command for command in mailbox.commands if command[0] == "fetch" and command[1] == "Projects"]
    assert len([uids for _, _, uids, fields in fetched if "HEADER" in fields]) == 1
    assert all("," not in uids for _, _, uids, fields in fetched if "BODY.PEEK[]" in fields)


def test_folder_that_returns_during_the_run_is_searched(archive, mailbox, monkeypatch):
    monkeypatch.setattr(ImapProvider, "live_batch_size", 1)
    for name in ("one", "two"):
        mailbox.add("Archive", mail(name))
    capture(archive, mailbox)
    for uid, (raw, _) in list(mailbox.folders["Archive"].items()):
        mailbox.add("Projects", raw)
        del mailbox.folders["Archive"][uid]
    attribute = mailbox.attributes.pop("Projects")
    events = []

    def report(email_id, status, reason, summary):
        events.append((status, reason))
        mailbox.attributes["Projects"] = attribute

    provider = connect(mailbox)
    prepare_cleanup(archive.archive_dir, source(provider), provider, report=report)
    assert events == [("ready", None), ("confirmed", "Moved to Projects")]


def test_message_that_is_downloaded_and_moved_during_the_run_is_followed(archive, mailbox, monkeypatch):
    monkeypatch.setattr(ImapProvider, "live_batch_size", 1)
    mailbox.add("Archive", mail("one"))
    capture(archive, mailbox)
    refile(mailbox)

    def candidates(*args, **kwargs):
        first = list(iter_candidate_ids(*args, **kwargs))
        yield from first
        mailbox.add("Archive", mail("two"))
        capture(archive, mailbox)
        refile(mailbox)
        yield from (email_id for email_id in iter_candidate_ids(*args, **kwargs) if email_id not in first)

    monkeypatch.setattr(cleanup_prepare, "iter_candidate_ids", candidates)
    assert prepare(archive, mailbox)[1] == [("confirmed", "Moved to Projects")] * 2


@pytest.mark.parametrize("flags,outcome", [((), "confirmed"), ((r"\Draft",), "held")])
def test_message_in_a_folder_that_returns_is_checked_again(archive, mailbox, flags, outcome):
    mailbox.add("Projects", mail("filed"))
    capture(archive, mailbox)
    ((uid, (raw, _)),) = mailbox.folders["Projects"].items()
    mailbox.folders["Projects"][uid] = raw, set(flags)
    lists = []

    def leave_out_once(command, answer):
        if command != "list":
            return answer
        lists.append(answer)
        return answer if len(lists) > 1 else ("OK", [row for row in answer[1] if b"Projects" not in row])

    mailbox.transform = leave_out_once
    assert [status for status, _ in prepare(archive, mailbox)[1]] == [outcome]


def copies_of(provider, raw, *origin):
    ((copies, _),) = provider.find_copies([raw], [_message_id(*origin)])
    return len(copies)


def test_folder_that_stops_to_show_mail_of_other_folders_is_searched(mailbox):
    raw = mail("moved")
    mailbox.add("Projects", raw)
    mailbox.add("Work", raw)
    mailbox.attributes["Work"] = r"\Flagged"
    provider = connect(mailbox)
    provider.verify_cleanup_account()
    assert copies_of(provider, raw, "Archive", "10", 1) == 1
    mailbox.attributes["Work"] = ""
    assert copies_of(provider, raw, "Archive", "10", 1) == 2


def test_message_from_a_folder_that_existed_only_during_the_run_is_found(mailbox):
    provider = connect(mailbox)
    provider.verify_cleanup_account()
    assert copies_of(provider, mail("first"), "Archive", "10", 1) == 0
    mailbox.add("Archive", mail("second"))  # Downloaded from a new folder, then moved, and the folder is gone
    assert copies_of(provider, mail("second"), "Temporary", "10", 5) == 1


def test_folder_without_a_next_uid_is_not_listed_for_each_message(mailbox):
    select = mailbox.select

    def select_without_next_uid(folder, readonly):
        answer = select(folder, readonly)
        del mailbox.untagged_responses["UIDNEXT"]
        return answer

    mailbox.select = select_without_next_uid
    uids = [mailbox.add("Archive", mail(name)) for name in ("one", "two", "three")]
    provider = connect(mailbox)
    provider.verify_cleanup_account()
    mailbox.commands.clear()
    for uid in uids:
        assert not provider.has_left(_message_id("Archive", "10", uid))
    assert mailbox.commands.count(("search", "Archive", None, "ALL")) == 1
    for uid in uids:
        assert copies_of(provider, mail("one"), "Archive", "10", uid) == 1
    assert mailbox.commands.count(("search", "Archive", None, "ALL")) == 2


def test_message_newer_than_the_list_of_its_folder_has_not_left(mailbox):
    provider = connect(mailbox)
    provider.verify_cleanup_account()
    first = mailbox.add("Archive", mail("first"))
    assert not provider.has_left(_message_id("Archive", "10", first))
    second = mailbox.add("Archive", mail("second"))
    assert not provider.has_left(_message_id("Archive", "10", second))
    del mailbox.folders["Archive"][second]
    third = mailbox.add("Archive", mail("third"))
    assert not provider.has_left(_message_id("Archive", "10", third))
    assert provider.has_left(_message_id("Archive", "10", second))


def test_lost_connection_stops_the_search_for_moved_messages(archive, mailbox, monkeypatch, owned):
    monkeypatch.setattr(ImapProvider, "live_batch_size", 1)
    mailbox.add("Archive", mail("second"))
    capture(archive, mailbox)
    for uid in list(mailbox.folders["Archive"]):
        mailbox.add("Projects", mailbox.folders["Archive"].pop(uid)[0])

    def lose(command, args):
        if command == "fetch" and "HEADER" in args[1]:
            raise ConnectionLost("The connection was lost")

    mailbox.before = lose
    result, events = prepare(archive, mailbox)
    assert (result["checked"], events) == (0, [("error", "The connection was lost")])
