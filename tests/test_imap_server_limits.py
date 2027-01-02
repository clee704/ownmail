"""A mail server cannot make a download hold or compute without bounds, or save a message under a wrong ID."""

import time

import pytest

from ownmail import roles, sidecar
from ownmail.archive import EmailArchive
from ownmail.config import validate_config
from ownmail.providers import imap
from ownmail.providers.base import ConnectionLost
from ownmail.providers.live_imap import _message_id
from tests.test_active_scope_config import config
from tests.test_cleanup_prepare import save_legacy
from tests.test_imap_cleanup import Mailbox, prepare
from tests.test_imap_cleanup import connect as connect_cleanup
from tests.test_imap_cleanup import mail as saved_mail
from tests.test_imap_provider import _imap_provider, _MailboxServer
from tests.test_live_imap_batch import provider_for
from tests.test_live_sync import sync

CONTENTS = "(RFC822.SIZE BODY.PEEK[])"


def _mail(number, size=1000):
    head = b"Message-ID: <%d@example.com>\r\nFrom: a@example.com\r\nSubject: Hello\r\n\r\n" % number
    return head + b"x" * (size - len(head))


class Server(_MailboxServer):
    """Keeps the requests, and can leave out the sizes that it is asked for."""

    def __init__(self, folders, tells_sizes=True):
        super().__init__(folders)
        self.tells_sizes = tells_sizes
        self.requests = []

    def uid(self, command, *args):
        self.requests.append(args)
        status, data = super().uid(command, *args)
        if not self.tells_sizes and "RFC822.SIZE" in args[1] and args[1] != CONTENTS:
            data = [b")" if isinstance(row, bytes) else row for row in data]
        return status, data

    def batches(self):
        return [list(map(int, uids.split(","))) for uids, fields in self.requests if fields == CONTENTS]


@pytest.fixture
def archive(tmp_path):
    return EmailArchive(tmp_path / "archive")


def _backup(archive, server, **options):
    return archive.backup(_imap_provider(server, **{"host": "imap.example.com", **options}))


def _contents(archive):
    return sorted(path.read_bytes() for path in archive.archive_dir.rglob("*.eml"))


@pytest.mark.parametrize("gmail", [False, True])
def test_download_batches_stay_within_the_byte_budget(archive, monkeypatch, gmail):
    monkeypatch.setattr(imap, "BATCH_BYTES", 2500)
    sizes = [1000, 1000, 1000, 2000, 400, 9000, 100, 100]
    messages = {uid: _mail(uid, size) for uid, size in enumerate(sizes, 1)}
    server = Server({"Everything": messages})
    if gmail:
        server.all_mail = "Everything"
    result = _backup(archive, server, host="imap.gmail.com" if gmail else "imap.example.com")
    assert result["success_count"] == len(messages)
    assert _contents(archive) == sorted(messages.values())
    assert server.batches() == [[1, 2], [3], [4, 5], [6], [7, 8]]
    # The scan of All Mail reads no sizes
    assert [fields for _, fields in server.requests].count("(UID RFC822.SIZE)") == int(gmail)


def test_messages_of_unknown_size_are_read_one_by_one(archive):
    messages = {uid: _mail(uid) for uid in range(1, 4)}
    server = Server({"Work": messages}, tells_sizes=False)
    assert _backup(archive, server)["success_count"] == 3
    assert server.batches() == [[1], [2], [3]]


def test_connection_that_ends_while_asking_for_sizes_keeps_the_mail_for_the_next_run(archive, monkeypatch):
    monkeypatch.setattr(imap, "FETCH_BATCH_SIZE", 2)
    server = Server({"All Mail": {uid: _mail(uid) for uid in range(1, 5)}})
    server.all_mail, answer, asked = "All Mail", server.uid, []

    def uid(command, *args):
        if args[1] == "(UID RFC822.SIZE)":
            asked.append(args[0])
            if len(asked) == 2:
                raise ConnectionLost("The connection ended")
        return answer(command, *args)

    server.uid = uid
    result = _backup(archive, server, host="imap.gmail.com")
    assert (result["success_count"], result["failed_ids"]) == (2, ["All Mail:3", "All Mail:4"])
    assert _backup(archive, server, host="imap.gmail.com")["success_count"] == 2


def test_live_batches_stay_within_the_byte_budget(archive, monkeypatch):
    monkeypatch.setattr(imap, "BATCH_BYTES", 100)
    provider = provider_for({"Projects": list(range(1, 6))})
    provider._conn.sizes = {1: 60, 2: 60, 3: 10, 4: 300}
    assert sync(archive, provider)["success_count"] == 5
    fetches = [command[2:] for command in provider._conn.commands if command[0] == "fetch"]
    assert [uids for uids, fields in fetches if "BODY.PEEK[]" in fields] == ["1", "2,3", "4", "5"]
    assert [uids for uids, fields in fetches if fields == "(UID RFC822.SIZE)"] == ["1,2,3,4,5"]


def test_cleanup_batches_stay_within_the_byte_budget(archive, monkeypatch):
    monkeypatch.setattr(imap, "BATCH_BYTES", 1)
    mailbox = Mailbox()
    for name in ("one", "two"):
        uid = mailbox.add("Archive", saved_mail(name))
        save_legacy(archive, connect_cleanup(mailbox), f"Archive:{uid}", labels=("Archive",), raw=saved_mail(name))
    assert prepare(archive, mailbox)[1] == [("confirmed", None)] * 2
    assert [command[2] for command in mailbox.commands if "BODY.PEEK[]" in command[-1]] == ["1", "2"]


@pytest.mark.parametrize("count", [1, 3])
def test_message_over_the_limit_is_reported_until_the_limit_allows_it(archive, capsys, count):
    messages = {uid: _mail(uid) for uid in range(1, count + 1)} | {1: _mail(1, 1_200_000)}
    server = Server({"Work": messages})
    reason = "Message 1 in Work has 1.2 MB, more than max_message_mb (1) allows"
    for saved in (count - 1, 0):
        result = _backup(archive, server, max_message_mb=1)
        assert (result["success_count"], result["failed_ids"]) == (saved, ["Work:1"])
        assert reason in capsys.readouterr().out
    assert not any(1 in batch for batch in server.batches())
    assert len(_contents(archive)) == count - 1
    assert _backup(archive, server, max_message_mb=2)["success_count"] == 1
    assert _contents(archive) == sorted(messages.values())


def test_live_sync_reports_a_message_over_the_limit_until_the_limit_allows_it(archive, capsys):
    provider = provider_for({"Projects": [1, 2]}, max_message_mb=1)
    provider._conn.sizes = {1: 1_200_000}
    for saved in (1, 0):
        result = sync(archive, provider)
        assert (result["success_count"], result["failed_ids"]) == (saved, [_message_id("Projects", "10", 1)])
        assert "Message 1 in Projects has 1.2 MB, more than max_message_mb (1) allows" in capsys.readouterr().out
    provider._max_message_mb = 2
    assert sync(archive, provider)["success_count"] == 1


@pytest.mark.parametrize("value", [0, -1, 1.5, True, "200", None])
def test_limit_must_be_a_positive_whole_number(value):
    assert validate_config(config("imap", max_message_mb=value)) == [
        "Source 'mail': max_message_mb must be a whole number of at least 1"
    ]


def test_limit_is_for_imap_sources():
    assert validate_config(config("imap", max_message_mb=1)) == []
    assert validate_config(config("gmail_api", max_message_mb=1)) == [
        "Source 'mail': max_message_mb is only supported for imap"
    ]


def test_flag_named_uid_does_not_change_which_message_is_saved(archive):
    server = Server({"Work": {1: _mail(1), 2: _mail(2)}})
    answer = server.uid

    def uid(command, *args):
        status, data = answer(command, *args)
        return status, [
            (row[0].replace(b"(UID", b"(FLAGS (UID 2) UID"), row[1]) if isinstance(row, tuple) else row for row in data
        ]

    server.uid = uid
    provider = _imap_provider(server, host="imap.example.com")
    ids, _ = provider.get_new_message_ids(None)
    results = provider.download_messages_batch(ids)
    assert {key: raw for key, (raw, *_) in results.items()} == {"Work:1": _mail(1), "Work:2": _mail(2)}


@pytest.mark.parametrize("label", ["&" * 60_000, "&-" * 30_000, "&a" * 30_000], ids=["open", "closed", "letters"])
def test_role_of_a_hostile_label_is_found_in_linear_time(label):
    start = time.perf_counter()
    assert roles.role_for_label(label, gmail=False) is None
    assert time.perf_counter() - start < 4  # Linear work takes milliseconds, quadratic work longer than this


@pytest.mark.parametrize("name", ["R&D-Trash", "&-A&D", "&2D0-", "&*-"])
def test_invalid_encoded_name_is_kept_as_it_is(name):
    assert roles._decode_folder_name(name) == name


def test_message_in_a_folder_with_a_very_long_name_is_saved_without_that_label(archive, capsys):
    longest, longer = "a" * imap.MAX_LABEL_LENGTH, "b" * (imap.MAX_LABEL_LENGTH + 1)
    server = Server({longest: {1: _mail(1)}, longer: {1: _mail(1), 2: _mail(2)}})
    assert _backup(archive, server)["success_count"] == 2
    labels = [sidecar.read_labels(path) for path in archive.archive_dir.rglob("*.eml")]
    assert sorted(labels) == [[], [longest]]
    assert capsys.readouterr().out.count("is not saved as a label") == 1
    membership = _imap_provider(server, host="imap.example.com").scan_folder_membership()
    assert membership == {f"{longest}:1": [longest], f"{longer}:1": [longest], f"{longer}:2": []}
