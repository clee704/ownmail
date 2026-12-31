"""Quick checks notice changes in Inbox through both kinds of provider, in a helper process of their own."""

import json
import queue
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import HttpMockSequence

from ownmail import credential_file, inbox_checks
from ownmail.live import LiveLookupError
from ownmail.providers import live_gmail, live_imap
from tests import test_imap_tls

authority = test_imap_tls.authority
server_for = test_imap_tls.server_for


def gmail(*responses):
    """A provider whose client gets these (status, body) answers, and the requests that it sent."""
    http = HttpMockSequence([({"status": str(status)}, json.dumps(body)) for status, body in responses])
    provider = Mock(_service=build("gmail", "v1", http=http))
    return provider, http.request_sequence


def history(*records, **fields):
    return 200, {"historyId": "20", "history": list(records), **fields}


def record(kind, labels, message_labels=None):
    message = {"id": "a"} if message_labels is None else {"id": "a", "labelIds": message_labels}
    return {kind: [{"message": message} if labels is None else {"message": message, "labelIds": labels}]}


@pytest.mark.parametrize(
    "records,changed",
    [
        ([], False),
        ([record("messagesAdded", None, ["UNREAD", "INBOX"])], True),
        ([record("messagesAdded", None, ["SENT"])], False),
        ([record("messagesAdded", None)], False),
        ([record("labelsRemoved", ["INBOX"])], True),
        ([record("labelsAdded", ["TRASH"]), record("labelsAdded", ["INBOX"])], True),
        ([record("labelsRemoved", ["UNREAD"], ["INBOX"])], False),
        ([record("messagesDeleted", None, ["INBOX"])], True),
        ([record("messagesDeleted", None, ["TRASH"])], False),
        ([record("messagesDeleted", None)], True),
    ],
)
def test_gmail_history_tells_whether_inbox_changed(records, changed):
    provider, requests = gmail(history(*records))
    assert live_gmail.check_inbox(provider, "10") == (changed, "20")
    ((uri, method, body, _),) = requests
    assert (urlsplit(uri).path, method, body) == ("/gmail/v1/users/me/history", "GET", None)
    assert parse_qs(urlsplit(uri).query)["startHistoryId"] == ["10"]


@pytest.mark.parametrize("last,changed", [([], False), ([record("labelsRemoved", ["INBOX"])], True)])
def test_gmail_reads_every_page_and_continues_from_the_first(last, changed):
    provider, requests = gmail(
        history(record("messagesAdded", None, ["SENT"]), nextPageToken="more"),
        history(*last, historyId="30"),
    )
    assert live_gmail.check_inbox(provider, "10") == (changed, "20")
    assert parse_qs(urlsplit(requests[1][0]).query)["pageToken"] == ["more"]


@pytest.mark.parametrize("position,answers", [(None, []), ("10", [(404, {})])], ids=["first check", "expired"])
def test_gmail_without_a_usable_position_counts_as_changed(position, answers):
    provider, requests = gmail(*answers, (200, {"historyId": "40"}))
    assert live_gmail.check_inbox(provider, position) == (True, "40")
    assert urlsplit(requests[-1][0]).path == "/gmail/v1/users/me/profile"


@pytest.mark.parametrize("answer,error", [((403, {}), HttpError), ((429, {}), HttpError), ((200, {}), LiveLookupError)])
def test_gmail_failure_is_not_an_unchanged_inbox(answer, error):
    provider, _ = gmail(answer)
    with pytest.raises(error):
        live_gmail.check_inbox(provider, "10")


def imap(*answers):
    return Mock(_conn=Mock(status=Mock(side_effect=answers)))


def status(messages, uidnext, uidvalidity=7):
    return "OK", [b'"INBOX" (MESSAGES %d UIDNEXT %d UIDVALIDITY %d)' % (messages, uidnext, uidvalidity)]


@pytest.mark.parametrize(
    "later,changed",
    [
        (status(5, 10), False),
        (("OK", [b"INBOX (uidvalidity 7 uidnext 10 messages 5)"]), False),
        (status(6, 11), True),
        (status(4, 10), True),
        (status(5, 11), True),  # One arrived and one left
        (status(5, 10, 8), True),
    ],
)
def test_imap_counts_tell_whether_inbox_changed(later, changed):
    provider = imap(status(5, 10), later)
    first, position = live_imap.check_inbox(provider, None)
    assert first
    assert live_imap.check_inbox(provider, position)[0] is changed


@pytest.mark.parametrize(
    "answer",
    [
        ("NO", [b"INBOX (MESSAGES 5 UIDNEXT 10 UIDVALIDITY 7)"]),
        ("OK", [None]),
        ("OK", [b"INBOX (MESSAGES 5 UIDNEXT 10)"]),
    ],
)
def test_imap_failure_is_not_an_unchanged_inbox(answer):
    with pytest.raises(LiveLookupError):
        live_imap.check_inbox(imap(answer), None)


def test_a_failing_source_waits_longer_each_time_and_keeps_its_position(monkeypatch, capsys):
    now = [1000.0]
    monkeypatch.setattr(inbox_checks.time, "monotonic", lambda: now[0])
    provider = Mock()
    provider.check_inbox.side_effect = lambda position: (True, "first")
    source = inbox_checks._Source("work", provider)
    assert source.changed()

    provider.check_inbox.side_effect = OSError("alice@example.com")
    for wait in (60, 120, 240, 480, 900, 900):
        tries = provider.check_inbox.call_count
        assert not source.changed()
        now[0] += wait - 1
        assert not source.changed()
        assert provider.check_inbox.call_count == tries + 1
        now[0] += 1
    output = capsys.readouterr()
    assert "'work' failed (OSError)" in output.err
    assert "alice" not in output.err + output.out

    provider.check_inbox.side_effect = lambda position: (position != "first", "second")
    assert not source.changed()
    assert provider.authenticate_saved.call_count == 7  # Signs in again after each failure
    provider.check_inbox.side_effect = OSError
    assert not source.changed()
    now[0] += 60
    provider.check_inbox.side_effect = lambda position: (position == "second", position)
    assert source.changed()


CONFIG = """
credential_store: file
sources:
  - {{name: work, type: imap, host: localhost, port: {port}, account: alice@example.com, active_downloads: true, {auth}}}
  - {{name: down, type: imap, host: localhost, port: 1, account: bob@example.com, active_downloads: true, {auth}}}
  - {{name: quiet, type: imap, host: localhost, port: 1, account: eve@example.com, active_downloads: false, {auth}}}
"""


def test_the_helper_answers_until_its_input_closes(server_for, authority, monkeypatch, tmp_path, capfd):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home"))
    monkeypatch.setenv(credential_file.PASSPHRASE, "correct horse")
    store = credential_file.CredentialFile(credential_file.default_path())
    for account in ("alice", "bob"):
        store.set_password("ownmail", f"imap-password/{account}@example.com", test_imap_tls.PASSWORD)
    server = server_for(test_imap_tls._certificate("localhost", authority))
    messages = 5
    server.answer = lambda command: (
        b"* STATUS INBOX (MESSAGES %d UIDNEXT 10 UIDVALIDITY 7)\r\nTAG OK done\r\n" % messages
        if command.startswith(b"STATUS")
        else None
    )
    config = tmp_path / "config.yaml"
    config.write_text(CONFIG.format(port=server.port, auth="auth: {secret_ref: 'keychain:x'}"))
    answers = queue.Queue()
    helper = inbox_checks.InboxHelper(config, lambda sender, changed: answers.put((sender, changed)))
    try:
        for expected in (["work"], []):
            helper.ask()
            assert answers.get(timeout=20) == (helper, expected)
        messages = 4
        helper.ask()
        assert answers.get(timeout=20) == (helper, ["work"])
    finally:
        helper.stop(at_once=False)
    assert answers.get(timeout=20) == (helper, None)
    server.stop()
    commands = [line.split()[1] for line in server.received]
    assert [command for command in commands if command != b"CAPABILITY"] == [
        b"LOGIN",
        b"STATUS",
        b"STATUS",
        b"STATUS",
        b"LOGOUT",
    ]
    output = capfd.readouterr()
    assert "'down' failed (ConnectionLost)" in output.err
    assert "example.com" not in output.err + output.out
    assert "quiet" not in output.err


def test_an_invalid_config_has_no_source_to_check():
    source = {"name": "work", "type": "imap", "host": "localhost", "account": "a", "active_downloads": True}
    assert inbox_checks.checked_sources({"sources": [source]}) == []
    source["auth"] = {"secret_ref": "keychain:x"}
    assert inbox_checks.checked_sources({"sources": [source, {**source, "name": "b", "active_downloads": False}]}) == [
        source
    ]


def test_a_helper_that_cannot_start_checking_reports_its_end(tmp_path):
    answers = queue.Queue()
    inbox_checks.InboxHelper(tmp_path / "missing.yaml", lambda sender, changed: answers.put(changed))
    assert answers.get(timeout=20) is None
