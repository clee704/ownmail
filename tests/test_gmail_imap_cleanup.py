"""Cleanup of Gmail over IMAP uses All Mail and Gmail's own conversation IDs."""

import re
from dataclasses import dataclass, field
from unittest.mock import MagicMock

import pytest

from ownmail import sidecar
from ownmail.archive import EmailArchive
from ownmail.cleanup import run_cleanup
from ownmail.cleanup_prepare import prepare_cleanup
from ownmail.live import LiveLookupError
from ownmail.providers import gmail_imap_cleanup
from ownmail.providers.gmail_imap_cleanup import FOLDER_SIZE_LIMITS
from ownmail.providers.imap import ImapProvider
from ownmail.providers.live_imap import _message_id
from tests.test_cleanup import files
from tests.test_cleanup_prepare import save_legacy
from tests.test_imap_cleanup import Mailbox, mail, warned
from tests.test_live_sync import sync

ALL, TRASH, SENT, DRAFTS = "[Gmail]/All Mail", "[Gmail]/Trash", "[Gmail]/Sent Mail", "[Gmail]/Drafts"
FEATURES = "IMAP4rev1 X-GM-EXT-1 UIDPLUS MOVE"
UNFINISHED = "The conversation has a message that is in Inbox, a draft, scheduled or snoozed"
UNCLEAR = "A message of the conversation is marked as deleted, or has an unknown label or flag"
ONLY_ALL_MAIL = "Only the copy in All Mail can be moved"
NOT_SHOWN = "All Mail and Trash do not show whether the message was moved"


@dataclass
class Message:
    raw: bytes
    thread: int
    labels: set
    flags: set = field(default_factory=set)
    found_by: str = ""  # A Gmail search that finds it although no label or flag shows why


class Gmail(Mailbox):
    """A Gmail server in memory: each folder shows the messages that have its label."""

    def __init__(self):
        self.messages = {}  # UID in All Mail -> message; the UIDs in other folders are different
        super().__init__(FEATURES)
        self.attributes = {
            "INBOX": "",
            "Work": "",
            ALL: r"\All",
            DRAFTS: r"\Drafts",
            SENT: r"\Sent",
            TRASH: r"\Trash",
            "[Gmail]/Spam": r"\Junk",
        }
        self.validity = dict.fromkeys(self.attributes, "10")
        self.others = 0  # Messages of other conversations in All Mail

    @property
    def folders(self):
        labels = {"INBOX": r"\Inbox", DRAFTS: r"\Draft", SENT: r"\Sent", TRASH: r"\Trash", "[Gmail]/Spam": r"\Spam"}
        found = {}
        for index, folder in enumerate(self.attributes):
            found[folder] = {
                uid + (0 if folder == ALL else 100 * (index + 1)): (message.raw, message.flags)
                for uid, message in self.messages.items()
                if (
                    not message.labels & {r"\Trash", r"\Spam", "hidden"}
                    if folder == ALL
                    else labels.get(folder, folder) in message.labels
                )
            }
        return found

    @folders.setter
    def folders(self, value):
        """Ignore the folders of an ordinary server."""

    def put(self, raw, *labels, thread=1, flags=(), found_by=""):
        uid = max(self.messages, default=0) + 1
        self.messages[uid] = Message(raw, thread, set(labels), set(flags), found_by)
        return uid

    def select(self, folder, readonly):
        answer = super().select(folder, readonly)
        if answer[0] == "OK":  # Each folder counts its own UIDs
            offset = 0 if self.selected == ALL else 100 * (list(self.attributes).index(self.selected) + 1)
            self.untagged_responses["UIDNEXT"] = [str(offset + self.next_uid()).encode()]
        return answer

    def next_uid(self):
        """In All Mail."""
        return max(self.messages, default=0) + 1

    def _message(self, uid):
        return self.messages[uid % 100]

    def response(self, code):
        if code == "EXISTS" and self.selected == ALL:
            return code, [str(len(self.folders[ALL]) + self.others).encode()]
        return super().response(code)

    def _search(self, _, criterion):
        gmail = re.fullmatch(
            r'(?:UID ([0-9,]+) )?(?:X-GM-(MSGID|THRID) ([0-9]+))? ?(UNDRAFT NOT )?(?:X-GM-RAW "([^"]*)")?', criterion
        )
        if not gmail:
            return super()._search(_, criterion)
        uids, kind, number, negated, raw = gmail.groups()
        found = []
        for uid in self.folders[self.selected]:
            if uids and str(uid) not in uids.split(","):
                continue
            message = self._message(uid)
            if kind and int(number) != (message.thread if kind == "THRID" else 0x1000 + uid % 100):
                continue
            names = {r"\Inbox": "in:inbox", r"\Draft": "in:drafts"}
            terms = {names[label] for label in message.labels if label in names} | {message.found_by}
            if raw and bool(terms & set(raw.split(" OR "))) == bool(negated):
                continue
            if negated and r"\Draft" in message.flags:
                continue
            found.append(uid)
        return "OK", [" ".join(map(str, found)).encode()]

    def _fetch(self, uids, fields):
        rows = []
        for number in map(int, uids.split(",")):
            if number not in self.folders[self.selected]:
                continue
            message = self._message(number)
            if fields == "(UID RFC822.SIZE)":
                rows.append(f"1 (UID {number} RFC822.SIZE {len(message.raw)})".encode())
                continue
            assert "X-GM-MSGID X-GM-THRID X-GM-LABELS" in fields
            labels = " ".join('"' + label.replace("\\", "\\\\") + '"' for label in sorted(message.labels))
            row = (
                f"1 (X-GM-THRID {message.thread} X-GM-MSGID {0x1000 + number % 100} X-GM-LABELS ({labels}) "
                f"UID {number} FLAGS ({' '.join(sorted(message.flags))})"
            )
            if "BODY" in fields:
                size = len(message.raw)
                rows += [(f"{row} RFC822.SIZE {size} BODY[] {{{size}}}".encode(), message.raw), b")"]
            else:
                rows.append(row.encode() + b")")
        return "OK", rows

    def _move(self, uid, folder):
        assert folder == f'"{TRASH}"'
        if int(uid) in self.folders[self.selected]:
            self._message(int(uid)).labels = {r"\Trash"}
        return "OK", [None]


def connect(mailbox, *, allow_cleanup=True):
    provider = ImapProvider("reader@example.test", MagicMock(), source_name="mail", allow_cleanup=allow_cleanup)
    provider._conn = mailbox
    return provider


def source(provider):
    return {"name": provider.source_name, "account": provider.account, "type": "imap"}


def capture(archive, mailbox):
    assert sync(archive, connect(mailbox))["error_count"] == 0
    mailbox.commands.clear()


def clean(archive, mailbox, *, apply=True, **kwargs):
    provider = connect(mailbox, **kwargs)
    events = []
    result = run_cleanup(archive.archive_dir, source(provider), provider, apply=apply, report=events.append)
    return result, [(event["status"], event["reason"]) for event in events]


def prepare(archive, mailbox):
    provider = connect(mailbox)
    events = []
    prepare_cleanup(
        archive.archive_dir,
        source(provider),
        provider,
        report=lambda email_id, status, reason, summary: events.append((status, reason)),
    )
    assert mailbox.changes() == []
    return events


@pytest.fixture
def archive(tmp_path):
    return EmailArchive(tmp_path / "archive")


@pytest.fixture
def mailbox():
    return Gmail()


@pytest.fixture
def filed(archive, mailbox):
    """The UID of a finished message that ownmail archived."""
    uid = mailbox.put(mail("filed"), "Work")
    capture(archive, mailbox)
    return uid


def test_preview_changes_nothing_and_apply_only_moves_the_message_from_all_mail(archive, mailbox, filed):
    owned = files(archive.archive_dir)
    assert clean(archive, mailbox, apply=False, allow_cleanup=False)[1] == [("eligible", None)]
    assert clean(archive, mailbox, allow_cleanup=False)[1] == [("denied", "Cleanup is not allowed for this source")]
    assert mailbox.changes() == []
    assert mailbox.messages[filed].labels == {"Work"}

    assert clean(archive, mailbox)[1] == [("trashed", None)]
    assert mailbox.changes() == [("move", ALL, str(filed), f'"{TRASH}"')]
    assert mailbox.messages[filed].labels == {r"\Trash"}
    mailbox.commands.clear()
    newest = mailbox.next_uid() - 1
    assert clean(archive, mailbox)[1] == [("held", "Server copy is absent")]
    # The first select checks the size of All Mail, and the listing answers for every message
    assert mailbox.commands == [("select", ALL), ("select", ALL), ("search", ALL, None, f"UID 1:{newest}")]
    assert files(archive.archive_dir) == owned


@pytest.mark.parametrize(
    "member,reason",
    [
        ({"labels": [r"\Inbox"]}, UNFINISHED),
        ({"labels": [r"\Inbox"], "flags": [r"\Deleted"]}, UNCLEAR),
        ({"labels": ["Work"], "flags": [r"\Deleted", r"\Later"]}, UNCLEAR),
        ({"labels": ["Work"], "flags": [r"\Draft"]}, UNFINISHED),
        ({"labels": [r"\Draft", "hidden"]}, UNFINISHED),  # Only the Drafts folder shows it
        ({"labels": [r"\Inbox", "hidden"]}, UNFINISHED),
        ({"found_by": "in:scheduled"}, UNFINISHED),
        ({"found_by": "in:snoozed"}, UNFINISHED),
        ({"labels": [r"\Muted"]}, UNCLEAR),
        ({"flags": [r"\Later"]}, UNCLEAR),
    ],
)
def test_unfinished_member_holds_the_whole_conversation(archive, mailbox, filed, member, reason):
    # Without reply headers, only Gmail's conversation ID connects the two
    member = mailbox.put(mail("member"), *member.pop("labels", ()), **member)
    assert clean(archive, mailbox)[1] == [("held", reason)]
    assert mailbox.changes() == []
    mailbox.messages[member] = Message(mail("member"), 1, {r"\Sent"})
    assert clean(archive, mailbox)[1] == [("trashed", None)]


def test_finished_members_and_other_conversations_do_not_hold_a_message(archive, mailbox, filed):
    mailbox.put(mail("sent"), r"\Sent", r"\Important", r"\Starred")
    mailbox.put(mail("archived"))
    mailbox.put(mail("erased"), r"\Trash")
    mailbox.put(mail("unwanted"), r"\Spam")
    mailbox.put(mail("other"), r"\Inbox", thread=2)
    mailbox.put(mail("another"), r"\Draft", thread=3)
    assert clean(archive, mailbox)[1] == [("trashed", None)]


def test_scheduled_folder_holds_the_conversation(archive, mailbox, filed):
    mailbox.attributes["Later"] = r"\Scheduled"
    mailbox.validity["Later"] = "10"
    member = mailbox.put(mail("member"), "Later", "hidden")
    assert clean(archive, mailbox)[1] == [("held", UNFINISHED)]
    del mailbox.messages[member]
    assert clean(archive, mailbox)[1] == [("trashed", None)]


def test_folder_list_with_a_warning_holds_the_message(archive, mailbox, filed):
    """A Scheduled folder that the list lacks would not be searched."""
    provider = connect(mailbox)
    provider.verify_cleanup_account()
    mailbox.transform = lambda command, answer: warned(mailbox, answer) if command == "list" else answer
    protection = provider.check_thread_protection(_message_id(ALL, "10", filed))
    assert not protection.allows_cleanup
    assert "warning with the folder list" in protection.reason


@pytest.mark.parametrize("size", sorted(FOLDER_SIZE_LIMITS))
def test_all_mail_with_the_size_of_a_limit_can_hide_messages(archive, mailbox, filed, size):
    mailbox.others = size - 1
    with pytest.raises(LiveLookupError, match=f"exactly {size} messages"):
        connect(mailbox).verify_cleanup_account()
    assert clean(archive, mailbox)[0]["errors"] == 1
    mailbox.others = size
    assert clean(archive, mailbox)[1] == [("trashed", None)]


def test_message_hidden_when_all_mail_is_listed_is_looked_up(archive, mailbox, filed, monkeypatch):
    monkeypatch.setattr(gmail_imap_cleanup, "FOLDER_SIZE_LIMITS", frozenset({2}))

    def limit(command, args):
        if command == "select":
            listing = len(mailbox.commands) == 1  # The first command checked the size
            (mailbox.messages[filed].labels.add if listing else mailbox.messages[filed].labels.discard)("hidden")
            if listing:
                mailbox.put(mail("new"), thread=2)
                mailbox.put(mail("newer"), thread=3)

    mailbox.before = limit
    assert clean(archive, mailbox)[1] == [("trashed", None)]
    assert [command[:2] for command in mailbox.commands[1:3]] == [("select", ALL), ("search", ALL)]


def test_run_continues_when_its_own_moves_reach_the_size_of_a_limit(archive, mailbox):
    for name in ("one", "two", "three"):
        mailbox.put(mail(name), thread=ord(name[1]))
    capture(archive, mailbox)
    mailbox.others = 1000 - 2
    assert [status for status, _ in clean(archive, mailbox)[1]] == ["trashed"] * 3


def finished(provider, uid, validity="10"):
    return provider.check_thread_protection(_message_id(ALL, validity, uid)).allows_cleanup


def test_all_mail_can_stay_at_the_size_of_a_limit_after_a_move(archive, mailbox, filed):
    moved = mailbox.put(mail("moved"), thread=2)
    mailbox.others = 999
    provider = connect(mailbox)
    provider.verify_cleanup_account()
    assert finished(provider, moved)
    assert provider.trash_message(_message_id(ALL, "10", moved), str(2)).status == "trashed"
    assert [finished(provider, filed) for _ in range(2)] == [True, True]  # 1000 messages
    mailbox.others = 998
    assert finished(provider, filed)
    mailbox.others = 999
    assert not finished(provider, filed)


def test_all_mail_that_falls_to_the_size_of_a_limit_without_a_move_holds_the_next_message(archive, mailbox, filed):
    mailbox.others = 1000
    provider = connect(mailbox)
    provider.verify_cleanup_account()
    assert finished(provider, filed)  # 1001 messages
    mailbox.others = 999  # The limit was turned on while one message could be hidden by it
    assert not finished(provider, filed)


@pytest.mark.parametrize(
    "change,next_uid",
    [
        ("new mail", None),
        ("new mail", b"unknown"),
        ("new mail", b"4294967296"),  # Too high for a UID
        ("new mail", b"0001"),
        ("rebuilt", None),
    ],
)
def test_change_at_the_size_of_a_limit_after_a_move_holds_the_next_message(archive, mailbox, filed, change, next_uid):
    if next_uid:
        select = mailbox.select

        def select_with_wrong_next_uid(folder, readonly):
            answer = select(folder, readonly)
            mailbox.untagged_responses["UIDNEXT"] = [next_uid]
            return answer

        mailbox.select = select_with_wrong_next_uid
    moved = mailbox.put(mail("moved"), thread=2)
    mailbox.others = 999
    provider = connect(mailbox)
    provider.verify_cleanup_account()
    assert finished(provider, moved)
    assert provider.trash_message(_message_id(ALL, "10", moved), str(2)).status == "trashed"
    if change == "rebuilt":
        mailbox.validity[ALL] = "11"
    else:
        mailbox.put(mail("new"), thread=3)
        mailbox.others = 998  # Two messages are gone and one is new, so the size proves nothing
    assert not finished(provider, filed, mailbox.validity[ALL])


@pytest.mark.parametrize("before", [999, 1002])  # New mail came in, or a limit was turned on
def test_all_mail_that_reaches_the_size_of_a_limit_in_another_way_holds_the_next_message(
    archive, mailbox, filed, before
):
    mailbox.others = before - 1
    provider = connect(mailbox)
    provider.verify_cleanup_account()
    mailbox.others = 1000 - 1
    protection = provider.check_thread_protection(_message_id(ALL, "10", filed))
    assert not protection.allows_cleanup
    assert "exactly 1000 messages" in protection.reason


@pytest.mark.parametrize(
    "change,reason",
    [
        (lambda server: server.attributes.pop(ALL), "turn on Show in IMAP for All Mail"),
        (lambda server: server.attributes.update(Work=r"\All"), "one All Mail folder"),
        (lambda server: server.attributes.pop(DRAFTS), "shows no Drafts"),
        (lambda server: server.attributes.pop(TRASH), "it marks 0"),
        (lambda server: setattr(server, "features", FEATURES.replace(" MOVE", "")), "cleanup needs: MOVE"),
        (lambda server: setattr(server, "features", FEATURES.replace("X-GM-EXT-1", "")), "needs: X-GM-EXT-1"),
    ],
)
def test_account_that_can_hide_mail_or_cannot_move_it_stops_the_run(archive, mailbox, filed, change, reason):
    mailbox.put(mail("another"), thread=2)
    capture(archive, mailbox)
    change(mailbox)
    with pytest.raises(LiveLookupError, match=reason):
        connect(mailbox).verify_cleanup_account()
    result, _ = clean(archive, mailbox)
    assert (result["checked"], result["errors"], result["trashed"]) == (1, 1, 0)
    assert mailbox.changes() == []


def test_copy_from_a_label_folder_is_held(archive, mailbox):
    del mailbox.attributes[ALL]
    mailbox.put(mail("filed"), "Work")
    capture(archive, mailbox)
    mailbox.attributes[ALL], mailbox.validity[ALL] = r"\All", "10"
    assert clean(archive, mailbox, apply=False)[1] == [("held", ONLY_ALL_MAIL)]
    provider = connect(mailbox)
    provider.verify_cleanup_account()
    result = provider.trash_message(_message_id("Work", "10", 201), "1")
    assert (result.status, result.reason) == ("held", ONLY_ALL_MAIL)
    assert mailbox.changes() == []


@pytest.mark.parametrize("problem", ["warning", "missing", "stranger", "incomplete", "renumbered"])
def test_conversation_that_cannot_be_read_completely_is_held(mailbox, problem):
    uid = mailbox.put(mail("filed"))
    member = mailbox.put(mail("member"), r"\Sent")
    stranger = mailbox.put(mail("stranger"), thread=2)
    provider = connect(mailbox)
    provider.verify_cleanup_account()
    found = {"missing": [member], "stranger": [uid, member, stranger], "incomplete": [uid, member, 9]}

    def transform(command, answer):
        if command == "search":
            if problem == "warning":
                return warned(mailbox, answer)
            if problem in found:
                return "OK", [" ".join(map(str, found[problem])).encode()]
        return answer

    mailbox.transform = transform
    if problem == "renumbered":
        mailbox.validity[ALL] = "11"
    protection = provider.check_thread_protection(_message_id(ALL, "10", uid))
    assert not protection.allows_cleanup
    assert protection.reason.startswith("Unfinished mail could not be checked: ")


@pytest.mark.parametrize(
    "change,reason",
    [
        (lambda message: message.labels.add(r"\Inbox"), "Server message is Active, discarded, or unconfirmed"),
        (lambda message: setattr(message, "thread", 2), "The message belongs to another conversation now"),
    ],
)
def test_message_that_changes_just_before_the_move_is_held(archive, mailbox, filed, change, reason):
    def interfere(command, args):
        if command == "select" and args == (ALL, False):
            change(mailbox.messages[filed])

    mailbox.before = interfere
    assert clean(archive, mailbox)[1] == [("held", reason)]
    assert mailbox.changes() == []


@pytest.mark.parametrize(
    "update,status",
    [
        (rb"1 (FLAGS (\Draft))", "held"),
        (rb"1 (UID 1 FLAGS (\Seen \Deleted))", "held"),
        (rb"1 (UID 1 FLAGS (\Seen))", "trashed"),
    ],
)
def test_flag_update_during_the_last_check_holds_the_message(archive, mailbox, filed, update, status):
    assert filed == 1
    mailbox.transform = lambda command, answer: (
        ("OK", [*answer[1], update]) if command == "fetch" and mailbox.writable else answer
    )
    assert [found for found, _ in clean(archive, mailbox)[1]] == [status]
    assert bool(mailbox.changes()) is (status == "trashed")


@pytest.mark.parametrize(
    "labels,status,reason",
    [
        ({"Work"}, "uncertain", "Gmail did not move the message"),
        ({"hidden"}, "denied", NOT_SHOWN),
        ("restored", "denied", NOT_SHOWN),
        (None, "denied", "The result of the move could not be checked"),
    ],
)
@pytest.mark.parametrize("answer", ["OK", "NO"])
def test_unproven_move_is_reported(archive, mailbox, filed, monkeypatch, labels, status, reason, answer):
    def move(uid, folder):
        if labels is None:
            mailbox.transform = lambda command, answer: ("NO", [b""]) if command == "search" else answer
        elif labels == "restored":  # Another client moved it back, which gives it a new UID
            mailbox.transform = lambda command, answer: (
                ("OK", [b"99" if mailbox.selected == ALL else b""]) if command == "search" else answer
            )
        else:
            mailbox.messages[filed].labels = labels
        return answer, [None]

    monkeypatch.setattr(mailbox, "_move", move)
    assert clean(archive, mailbox)[1] == [(status, reason)]


@pytest.mark.parametrize(
    "rest,event",
    [
        (b"", ("held", "Server contents do not have the size that the server reports")),
        (b"!", ("error", "Current server account or message state could not be verified")),
    ],
)
def test_message_that_the_server_cuts_short_is_not_moved(archive, mailbox, filed, monkeypatch, rest, event):
    fetch = mailbox._fetch
    size = len(mailbox.messages[filed].raw)

    def cut_short(uids, fields):
        if "]<" in fields:
            return "OK", [(b"1 (UID %d BODY[]<%d> {%d}" % (filed, size, len(rest)), rest), b")"]
        status, rows = fetch(uids, fields)
        larger = b"RFC822.SIZE %d" % (size + 1)
        return status, [
            (row[0].replace(b"RFC822.SIZE %d" % size, larger), row[1]) if isinstance(row, tuple) else row
            for row in rows
        ]

    monkeypatch.setattr(mailbox, "_fetch", cut_short)
    assert clean(archive, mailbox)[1] == [event]
    assert mailbox.changes() == []


def test_message_in_both_all_mail_and_trash_stops_the_run(archive, mailbox, filed):
    mailbox.put(mail("another"), thread=2)
    capture(archive, mailbox)
    mailbox.transform = lambda command, answer: ("OK", [b"1"]) if command == "search" and mailbox.changes() else answer
    result, events = clean(archive, mailbox)
    assert events == [("denied", NOT_SHOWN)]
    assert len(mailbox.changes()) == 1


def test_older_copy_is_confirmed_with_its_gmail_id_and_then_moved(archive, mailbox):
    raw = mail("older")
    uid = mailbox.put(raw, r"\Sent", "Work", r"\Important")
    _, path = save_legacy(archive, connect(mailbox), f"{ALL}:{uid}", labels=(ALL, SENT, "Work"), raw=raw)
    assert clean(archive, mailbox)[1][0][0] == "held"
    assert prepare(archive, mailbox) == [("confirmed", None)]
    proof = sidecar.read_metadata(path)["confirmed"]
    assert (proof["provider_id"], proof["identity"]) == (_message_id(ALL, "10", uid), "gmail:1001")
    assert prepare(archive, mailbox) == [("ready", None)]

    sidecar.write_metadata(path, {**sidecar.read_metadata(path), "confirmed": {**proof, "identity": "gmail:1002"}})
    reason = "Server message identity does not match the owned copy"
    assert clean(archive, mailbox)[1] == [("held", reason)]
    sidecar.write_metadata(path, {**sidecar.read_metadata(path), "confirmed": proof})
    assert clean(archive, mailbox)[1] == [("trashed", None)]


@pytest.mark.parametrize(
    "folder,labels,reason",
    [
        ("Work", ("Work", SENT), "Saved from a label folder; cleanup needs the copy in All Mail"),
        (ALL, (ALL, SENT), "Labels only on the server: Work"),
        (ALL, (ALL, "Work"), f"Labels only on the server: {SENT}"),
    ],
)
def test_older_copy_that_cannot_be_confirmed_stays_held(archive, mailbox, folder, labels, reason):
    raw = mail("older")
    uid = mailbox.put(raw, r"\Sent", "Work")
    saved = f"{folder}:{uid if folder == ALL else uid + 200}"
    save_legacy(archive, connect(mailbox), saved, labels=labels, raw=raw)
    assert prepare(archive, mailbox) == [("held", reason)]
    assert clean(archive, mailbox)[1][0][0] == "held"


@pytest.mark.parametrize("proven,event", [(True, ("ready", None)), (False, ("held", "Server copy is absent"))])
def test_absent_message_is_not_looked_for_in_label_folders(archive, mailbox, proven, event):
    raw = mail("older")
    uid = mailbox.put(raw, "Work")
    save_legacy(archive, connect(mailbox), f"{ALL}:{uid}", labels=(ALL, "Work"), raw=raw)
    if proven:
        assert prepare(archive, mailbox) == [("confirmed", None)]
    mailbox.messages[uid + 1] = mailbox.messages.pop(uid)
    assert prepare(archive, mailbox) == [event]
