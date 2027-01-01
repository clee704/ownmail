"""A server that sends only the first part of a message must not cause the loss of the rest."""

import imaplib
import re

import pytest

from ownmail import sidecar
from ownmail.archive import EmailArchive
from ownmail.providers.base import ConnectionLost
from ownmail.providers.imap import ImapProvider
from tests.test_cleanup_prepare import save_legacy
from tests.test_imap_cleanup import Mailbox, capture, clean, connect, mail, prepare
from tests.test_live_sync import owned_rows, sync

CUT = 200  # Within the body of a long message and after the end of an ordinary one
WRONG_SIZE = "Server contents do not have the size that the server reports"
WARNED = "The server gave a warning with the message contents"
CUT_SHORT = "The IMAP server sent only the first part of the message"
ACTIVE = pytest.mark.parametrize("active", [False, True], ids=["ordinary", "active"])


def long(name):
    return mail(name) + b" that goes on" * 20


def literal(uid, start, rest):
    return "OK", [(b"1 (UID %d BODY[]<%d> {%d}" % (uid, start, len(rest)), rest), b")"]


def quoted(uid, start, rest):
    """As iCloud answers, at least if there is nothing left."""
    return "OK", [b'1 (UID %d BODY[]<%d> "%s")' % (uid, start, rest)]


def nothing(uid, start, rest):
    """The server does not know that it has more."""
    return literal(uid, start, b"")


def unsupported(uid, start, rest):
    raise imaplib.IMAP4.error("BAD")


class Server(Mailbox):
    """An IMAP server that can send less than a message has, and report any size."""

    def __init__(self):
        super().__init__()
        self.sends = None  # How many bytes of each message, None for all
        self.size = len  # What it reports for a message, as a function of its contents
        self.size_last = False  # Send the size after the contents
        self.warns = False
        self.rest = literal  # How it answers a request for a later part

    def _fetch(self, uids, fields):
        part = re.fullmatch(r"\(BODY\.PEEK\[\]<([0-9]+)\.1>\)", fields)
        if part:
            start = int(part[1])
            raw = self.folders[self.selected][int(uids)][0]
            return self.rest(int(uids), start, raw[start : start + 1])
        status, rows = super()._fetch(uids, fields)
        if "BODY.PEEK[]" not in fields:
            return status, rows
        if self.warns:
            self.untagged_responses["NO"] = [b"Some contents could not be read"]
        found = []
        for head, raw in rows[::2]:
            size = self.size(raw)
            size = b"" if size is None else b" RFC822.SIZE %d" % size
            sent = raw[: self.sends]
            head = re.sub(rb" RFC822\.SIZE .*", b"" if self.size_last else size, head)
            found += [(head + b" BODY[] {%d}" % len(sent), sent), (size if self.size_last else b"") + b")"]
        return status, found

    def asked_for_more(self):
        return [command for command in self.commands if "<" in str(command[-1])]


@pytest.fixture
def archive(tmp_path):
    return EmailArchive(tmp_path / "archive")


@pytest.fixture
def server():
    return Server()


def saved(archive):
    return sorted((archive.archive_dir / filename).read_bytes() for _, filename in owned_rows(archive))


DOUBTS = pytest.mark.parametrize(
    "size,warns,rest,outcome",
    [
        (len, False, literal, None),
        (len, False, quoted, None),
        (len, False, nothing, WRONG_SIZE),
        (len, False, unsupported, WRONG_SIZE),
        (lambda raw: None, False, literal, None),
        (lambda raw: None, False, nothing, WRONG_SIZE),
        (lambda raw: CUT - 1, False, nothing, WRONG_SIZE),
        (lambda raw: CUT, True, literal, None),
        (lambda raw: CUT, True, nothing, WARNED),
    ],
    ids=[
        "more",
        "more, quoted",
        "no more",
        "no answer",
        "no size, more",
        "no size",
        "small size",
        "warning, more",
        "warning",
    ],
)


@DOUBTS
def test_cleanup_keeps_a_message_of_which_only_the_first_part_was_compared(archive, server, size, warns, rest, outcome):
    whole = long("filed")
    uid = server.add("Archive", whole[:CUT])
    capture(archive, server)  # By a version that did not compare sizes
    server.folders["Archive"][uid] = (whole, set())
    server.sends, server.size, server.warns, server.rest = CUT, size, warns, rest

    unverified = ("error", "Current server account or message state could not be verified")
    assert clean(archive, server)[1] == [("held", outcome) if outcome else unverified]
    assert len(server.asked_for_more()) == 1
    assert server.changes() == []


@DOUBTS
@pytest.mark.parametrize("folder", ["Archive", "Projects"], ids=["in place", "moved"])
def test_first_part_of_a_message_is_never_confirmed(archive, server, folder, size, warns, rest, outcome):
    whole = long("older")
    _, path = save_legacy(archive, connect(server), "Archive:1", labels=("Archive",), raw=whole[:CUT])
    server.add(folder, whole)
    server.sends, server.size, server.warns, server.rest = CUT, size, warns, rest

    place = "this message" if folder == "Archive" else "a message with the same headers"
    unread = ("error", f"The server could not return {place}")
    assert prepare(archive, server)[1] == [("held", outcome) if outcome else unread]
    assert server.asked_for_more()
    assert "confirmed" not in sidecar.read_metadata(path)


@pytest.mark.parametrize("rest", [literal, nothing])
@pytest.mark.parametrize("kept", [None, CUT], ids=["whole", "first part"])
def test_another_copy_that_was_cut_short_is_not_ignored(archive, server, rest, kept):
    """It can be equal to the moved message, and then neither of the two is the only copy."""
    whole = long("older")
    save_legacy(archive, connect(server), "Archive:1", labels=("Archive",), raw=whole[:kept])
    server.add("Projects", whole)
    server.add("Work", whole)
    ordinary, server.rest = server._fetch, rest

    def fetch(uids, fields):
        server.sends = CUT if server.selected == "Work" else None
        return ordinary(uids, fields)

    server._fetch = fetch
    unread = ("error", "The server could not return a message with the same headers")
    # The copy that equals the saved first part can itself be the whole message
    assert prepare(archive, server)[1] == [("held", WRONG_SIZE) if kept and rest is nothing else unread]


@pytest.mark.parametrize("batch_size", [1, 50])
@pytest.mark.parametrize("warns", [False, True], ids=["size", "warning"])
def test_first_part_that_equals_one_saved_copy_is_not_ignored_for_the_whole_one(
    archive, server, monkeypatch, batch_size, warns
):
    monkeypatch.setattr(ImapProvider, "live_batch_size", batch_size)
    whole = long("older")
    save_legacy(archive, connect(server), "Archive:1", labels=("Archive",), raw=whole[:CUT])
    save_legacy(archive, connect(server), "Archive:2", labels=("Archive",), raw=whole)
    server.add("Projects", whole)
    server.sends, server.rest, server.warns = CUT, nothing, warns
    server.size = (lambda raw: CUT) if warns else len

    unread = ("error", "The server could not return a message with the same headers")
    assert {unread, ("held", WARNED if warns else WRONG_SIZE)} <= set(prepare(archive, server)[1])


def test_connection_that_ends_during_the_check_stops_cleanup(archive, server):
    server.add("Archive", long("filed"))
    capture(archive, server)
    server.size = lambda raw: len(raw) + 1

    def lose(*_):
        raise ConnectionLost("The connection ended")

    server.rest = lose
    assert clean(archive, server)[1] == [("error", "The connection ended")]
    assert server.changes() == []


@ACTIVE
@pytest.mark.parametrize("others", [0, 1], ids=["alone", "in a batch"])
@pytest.mark.parametrize("size", [len, lambda raw: None], ids=["size", "no size"])
@pytest.mark.parametrize("rest", [literal, quoted])
def test_download_reports_a_cut_short_message_and_the_next_run_saves_it(
    archive, server, capsys, active, others, size, rest
):
    short = [mail(f"{number}") for number in range(others)]
    whole = long("long")
    for raw in [*short, whole]:
        server.add("Archive", raw)
    server.sends, server.size, server.rest = CUT, size, rest
    download = sync if active else EmailArchive.backup

    result = download(archive, connect(server))
    assert (result["success_count"], result["error_count"]) == (others, 1)
    assert saved(archive) == short
    assert active or CUT_SHORT in capsys.readouterr().out

    server.sends = None
    result = download(archive, connect(server))
    assert result["error_count"] == 0
    assert saved(archive) == sorted([*short, whole])


@ACTIVE
@pytest.mark.parametrize("others", [0, 1], ids=["alone", "in a batch"])
@pytest.mark.parametrize("rest", [literal, quoted, nothing, unsupported])
@pytest.mark.parametrize(
    "size",
    [lambda raw: len(raw) + 5, lambda raw: len(raw) - 5, lambda raw: None],
    ids=["too large", "too small", "none"],
)
def test_whole_message_with_a_wrong_size_is_saved_and_stays_on_the_server(archive, server, active, others, rest, size):
    messages = sorted(mail(f"{number}") for number in range(others + 1))
    for raw in messages:
        server.add("Archive", raw)
    server.size, server.rest = size, rest

    result = (sync if active else EmailArchive.backup)(archive, connect(server))
    assert (result["success_count"], result["error_count"]) == (len(messages), 0)
    assert saved(archive) == messages
    if active:
        assert clean(archive, server)[1] == [("held", WRONG_SIZE)] * len(messages)


@ACTIVE
@pytest.mark.parametrize("size_last", [False, True])
def test_right_size_needs_no_second_request(archive, server, active, size_last):
    for name in ("one", "two"):
        server.add("Archive", mail(name))
    server.size_last = size_last
    assert (sync if active else EmailArchive.backup)(archive, connect(server))["success_count"] == 2
    assert server.asked_for_more() == []


def size_apart(number, head, size):
    return [b"%d (UID %d%s)" % (number, number, size), (head.replace(size, b""), None)]


def size_with_flags_apart(number, head, size):
    return [b"%d (UID %d FLAGS ()%s)" % (number, number, size), (head.replace(size, b""), None)]


def size_twice(number, head, size):
    return [b"%d (%s UID %d)" % (number, size.strip(), number), (head, None)]


def one_size_apart(number, head, size):
    return (size_apart if number == 1 else small_letters)(number, head, size)


def small_letters(number, head, size):
    return [(head.replace(size, size.lower()), None)]


@ACTIVE
@pytest.mark.parametrize(
    "form,requests",
    [
        (size_apart, 2),
        (size_with_flags_apart, 2),
        (size_twice, 0),
        (one_size_apart, 1),
        (small_letters, 0),
    ],
)
def test_other_forms_of_the_size(archive, server, active, form, requests):
    messages = [mail("one"), mail("two")]
    for raw in messages:
        server.add("Archive", raw)
    ordinary, server.rest = server._fetch, nothing

    def fetch(uids, fields):
        status, rows = ordinary(uids, fields)
        if fields.count("BODY.PEEK[]") != 1 or "<" in fields:
            return status, rows
        found = []
        for number, (head, raw) in enumerate(rows[::2], 1):
            size = re.search(rb" RFC822\.SIZE [0-9]+", head)[0]
            for answer in form(number, head, size):
                found += [(answer[0], raw), b")"] if isinstance(answer, tuple) else [answer]
        return status, found

    server._fetch = fetch
    assert (sync if active else EmailArchive.backup)(archive, connect(server))["error_count"] == 0
    assert saved(archive) == sorted(messages)
    assert len(server.asked_for_more()) == requests


@pytest.mark.parametrize(
    "answer,cut",
    [
        (("OK", [(b"1 (UID 1 BODY[]<5> {1}", b"x"), b")"]), True),
        (("OK", [(b"1 (BODY[]<5> {1}", b"x"), b" UID 1)"]), True),
        (("OK", [rb'1 (UID 1 BODY[]<5> "\"")']), True),
        (("OK", [b"2 (FLAGS ())", (b"1 (UID 1 BODY[]<5> {1}", b"x"), b")"]), True),
        (("OK", [(b"1 (uid 1 body[]<5> {1}", b"x"), b")"]), True),
        (("OK", [(b"2 (UID 2 BODY[]<5> {1}", b"x"), b")"]), False),  # Another message
        (("OK", [(b"2 (BODY[]<5> {1}", b"x"), b" UID 2)"]), False),
        (("OK", [(b"1 (BODY[]<5> {1}", b"x"), b")"]), False),  # Of no known message
        (("OK", [(b"1 (UID 1 BODY[]<5> {2}", b"xy"), b")"]), False),  # More than requested
        (("OK", [b'1 (UID 1 BODY[]<5> "xy")']), False),
        (("OK", [(b"1 (UID 1 BODY[]<5> {1}", b""), b")"]), False),
        (("OK", [(b"1 (UID 1 BODY[]<5> {1}", b")"), b""]), False),  # Counted, but not sent
        (("OK", [(b"1 (BODY[]<5> {1}", b" "), b"UID 1)"]), False),
        (("OK", [(b"1 (UID 1 BODY[]<5> {01}", b"x"), b")"]), True),
        (("OK", [b'2 (UID 2 FLAGS (UID 1) BODY[]<5> "x")']), False),  # UID is also a valid flag
        (("OK", [(b"1 (UID 1 BODY[]<5> {0}", b""), b")"]), False),
        (("OK", [b'1 (UID 1 BODY[]<5> "")']), False),
        (("OK", [b"1 (UID 1 BODY[]<5> NIL)"]), False),
        (("OK", [(b"1 (UID 1 BODY[]<0> {1}", b"b"), b")"]), False),  # Another part
        (("OK", [(b"1 (UID 1 RFC822.SIZE 9 BODY[] {5}", b"body1"), b")"]), False),  # The same answer again
        (("OK", [None]), False),
        (("NO", [(b"1 (UID 1 BODY[]<5> {1}", b"x"), b")"]), False),
        (("NO", None), False),
    ],
)
def test_only_a_byte_after_the_contents_proves_that_they_were_cut_short(server, answer, cut):
    server.add("Archive", b"body1")
    server.size = lambda raw: 9
    server.rest = lambda *_: answer
    provider = connect(server)
    if cut:
        with pytest.raises(RuntimeError, match=CUT_SHORT):
            provider.download_message("Archive:1")
    else:
        assert provider.download_message("Archive:1") == (b"body1", ["Archive"])
    assert len(server.asked_for_more()) == 1


@ACTIVE
def test_connection_that_ends_during_the_check_keeps_the_earlier_batches(archive, server, monkeypatch, active):
    monkeypatch.setattr("ownmail.providers.imap.FETCH_BODY_BATCH_SIZE", 1)
    monkeypatch.setattr(ImapProvider, "live_batch_size", 1)
    messages = [mail(name) for name in ("one", "two")]
    for raw in messages:
        server.add("Archive", raw)
    server.size = lambda raw: len(raw) + (raw == messages[1])

    def lose(*_):
        raise ConnectionLost("The connection ended")

    server.rest = lose
    download = sync if active else EmailArchive.backup
    download(archive, connect(server))
    assert saved(archive) == messages[:1]

    server.rest = nothing
    assert download(archive, connect(server))["error_count"] == 0
    assert saved(archive) == sorted(messages)


def test_connection_that_ends_during_the_check_keeps_the_rest_of_the_batch(archive, server):
    messages = [mail(name) for name in ("one", "two")]
    for raw in messages:
        server.add("Archive", raw)
    server.size = lambda raw: len(raw) + (raw == messages[0])

    def lose(*_):
        raise ConnectionLost("The connection ended")

    server.rest = lose
    archive.backup(connect(server))
    assert len(server.asked_for_more()) == 1
    assert saved(archive) == messages[1:]


def test_two_sizes_that_differ_are_no_proof_of_a_whole_message(archive, server):
    whole = long("filed")
    uid = server.add("Archive", whole[:CUT])
    capture(archive, server)
    server.folders["Archive"][uid] = (whole, set())
    server.sends, server.size, server.rest = CUT, lambda raw: CUT, nothing
    ordinary = server._fetch

    def fetch(uids, fields):
        status, rows = ordinary(uids, fields)
        apart = [b"1 (UID %d RFC822.SIZE %d)" % (uid, len(whole))] if "RFC822.SIZE" in fields else []
        return status, apart + rows

    server._fetch = fetch
    assert clean(archive, server)[1] == [("held", WRONG_SIZE)]
    assert server.changes() == []


def test_download_does_not_take_the_size_from_a_flag(archive, server):
    whole = long("filed")
    server.add("Archive", whole)
    server.sends = CUT
    ordinary = server._fetch

    def fetch(uids, fields):
        status, rows = ordinary(uids, fields)
        if "RFC822.SIZE" in fields:
            rows = [(rows[0][0].replace(b"(", b"(FLAGS (rfc822.size %d) " % CUT, 1), rows[0][1]), rows[1]]
        return status, rows

    server._fetch = fetch
    assert archive.backup(connect(server))["error_count"] == 1
    with pytest.raises(RuntimeError, match=CUT_SHORT):
        connect(server).download_message("Archive:1")


@pytest.mark.parametrize("rest", [literal, nothing])
def test_whole_copy_in_the_same_answer_is_saved(archive, server, rest):
    whole = long("filed")
    for raw in (whole, mail("other")):
        server.add("Archive", raw)
    server.rest = rest
    ordinary = server._fetch

    def fetch(uids, fields):
        status, rows = ordinary(uids, fields)
        if "RFC822.SIZE" in fields:
            head = rows[0][0].replace(b"BODY[] {%d}" % len(whole), b"BODY[] {%d}" % CUT)
            rows = [(head, whole[:CUT]), b")", *rows]
        return status, rows

    server._fetch = fetch
    assert archive.backup(connect(server))["error_count"] == 0
    assert saved(archive) == sorted([whole, mail("other")])
