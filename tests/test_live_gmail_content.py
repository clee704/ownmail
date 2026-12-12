"""Content refreshes share catalog reads while preserving each fresh observation."""

import base64
from unittest.mock import MagicMock, call

import pytest
from googleapiclient.errors import HttpError

from ownmail.archive import EmailArchive
from ownmail.live import LiveLookupError, LiveMessage
from tests import test_live_gmail_batch
from tests.test_live_gmail_batch import GmailTransport, provider_for
from tests.test_live_providers import gmail

batch_retry_sleep = test_live_gmail_batch.batch_retry_sleep


def test_normal_downloads_batch_initial_content_reuse_unchanged_cache_and_fetch_one_change(tmp_path):
    transport = GmailTransport(101)
    for message in transport.messages.values():
        message["labelIds"] = ["INBOX", "Label_1"]
    provider = provider_for(transport)
    archive = EmailArchive(tmp_path / "archive")

    initial = archive.backup(provider, active_downloads=True)
    assert initial["active_complete"]
    assert initial["active_refreshed"] == 101
    assert transport.requests == {
        ("GET", "/gmail/v1/users/me/labels"): 4,
        ("GET", "/gmail/v1/users/me/messages"): 8,
        ("GET", "/gmail/v1/users/me/profile"): 1,
        ("POST", "/batch"): 6,
    }
    assert transport.batch_formats == {"minimal": 101, "raw": 101}
    transport.requests.clear()
    transport.batch_formats.clear()
    transport.catalog["labels"][-1]["name"] = "Renamed"

    repeated = archive.backup(provider, active_downloads=True)
    assert repeated["active_complete"]
    assert transport.requests == {
        ("GET", "/gmail/v1/users/me/labels"): 1,
        ("GET", "/gmail/v1/users/me/messages"): 7,
        ("GET", "/gmail/v1/users/me/history"): 1,
        ("POST", "/batch"): 3,
    }
    assert transport.batch_formats == {"minimal": 101}
    assert all(entry["labels"] == ["INBOX", "Renamed"] for entry in archive.active_cache().list_entries())
    transport.requests.clear()
    transport.batch_formats.clear()
    changed_raw = b"From: sender@example.test\r\nSubject: changed\r\n\r\nEdited body"
    transport.messages["m25"].update(raw=base64.urlsafe_b64encode(changed_raw).decode(), historyId="1001")

    changed = archive.backup(provider, active_downloads=True)
    assert changed["active_complete"]
    assert transport.requests == {
        ("GET", "/gmail/v1/users/me/labels"): 2,
        ("GET", "/gmail/v1/users/me/messages"): 7,
        ("GET", "/gmail/v1/users/me/history"): 1,
        ("POST", "/batch"): 4,
    }
    assert transport.batch_formats == {"minimal": 101, "raw": 1}
    cache = archive.active_cache()
    entry = next(entry for entry in cache.list_entries() if entry["provider_id"] == "m25")
    assert cache.read(entry["id"]) == changed_raw


@pytest.mark.parametrize("include_labels", [True, False])
def test_content_batches_share_one_fresh_catalog_and_round_trip_per_fifty_messages(include_labels):
    transport = GmailTransport(101)
    provider = provider_for(transport, include_labels=include_labels)
    assert provider.live_batch_size == 50
    messages = provider.read_live_messages(list(transport.messages))
    assert list(messages) == list(transport.messages)
    for message_id, message in messages.items():
        expected = transport.messages[message_id]
        assert message.message_id == message_id
        assert message.raw == base64.urlsafe_b64decode(expected["raw"])
        assert message.content_revision == expected["historyId"]
        assert message.labels == (("Projects",) if include_labels else ())
    assert transport.requests == {("GET", "/gmail/v1/users/me/labels"): 3, ("POST", "/batch"): 3}
    assert transport.batch_sizes == [50, 50, 1]
    assert transport.batch_formats == {"raw": 101}


def test_raw_batch_refreshes_lifecycle_labels_and_revision_after_listing():
    transport = GmailTransport(3)
    provider = provider_for(transport)
    snapshot = provider.list_live_messages()
    assert [message.state for message in snapshot.messages] == ["eligible"] * 3
    transport.messages["m0"].update(labelIds=["INBOX", "Label_1"], historyId="10")
    transport.messages["m1"].update(labelIds=["TRASH"], historyId="11", raw=None)
    transport.messages["m2"].update(labelIds=["SCHEDULED"], historyId="12")
    transport.catalog["labels"][-1]["name"] = "Renamed"
    messages = provider.read_live_messages(list(transport.messages))
    assert [message.state for message in messages.values()] == ["active", "discarded", "unknown"]
    assert messages["m0"].labels == ("INBOX", "Renamed")
    assert messages["m1"].raw is None
    assert messages["m2"].raw
    assert [message.content_revision for message in messages.values()] == ["10", "11", "12"]


@pytest.mark.parametrize("status", [403, 404, 429, 500, 503])
def test_content_batch_only_member_not_found_confirms_absence(status, batch_retry_sleep):
    transport = GmailTransport(3)
    transport.errors["m1"] = status
    messages = provider_for(transport).read_live_messages(list(transport.messages))
    assert isinstance(messages["m0"], LiveMessage)
    assert isinstance(messages["m2"], LiveMessage)
    if status == 404:
        assert messages["m1"] is None
    else:
        assert isinstance(messages["m1"], LiveLookupError)
        assert "private" not in str(messages["m1"])
        assert isinstance(messages["m1"].__cause__, HttpError)
        assert messages["m1"].__cause__.resp.status == status
    attempts = 3 if status in {429, 503} else 1
    assert transport.member_requests == {("raw", "m0"): 1, ("raw", "m1"): attempts, ("raw", "m2"): 1}
    assert batch_retry_sleep.call_args_list == ([call(1.0), call(2.0)] if attempts == 3 else [])


def test_content_retries_preserve_successes_and_permanent_member_results(batch_retry_sleep):
    transport = GmailTransport(5)
    transport.errors = {"m1": [429, 200], "m2": 403, "m3": 404, "m4": [503, 503, 200]}
    messages = provider_for(transport).read_live_messages(list(transport.messages))
    assert [key for key, value in messages.items() if isinstance(value, LiveMessage)] == ["m0", "m1", "m4"]
    assert isinstance(messages["m2"], LiveLookupError)
    assert messages["m3"] is None
    assert transport.batch_members == [["m0", "m1", "m2", "m3", "m4"], ["m1", "m4"], ["m4"]]
    assert transport.requests["GET", "/gmail/v1/users/me/labels"] == 1
    assert batch_retry_sleep.call_args_list == [call(1.0), call(2.0)]


def test_exhausted_content_retry_preserves_cached_bytes_and_capture_cursor(tmp_path, batch_retry_sleep):
    transport = GmailTransport(1)
    transport.messages["m0"]["labelIds"] = ["INBOX", "Label_1"]
    provider = provider_for(transport)
    archive = EmailArchive(tmp_path / "archive")
    assert archive.backup(provider, active_downloads=True)["active_complete"]
    cache = archive.active_cache()
    entry = cache.list_entries()[0]
    original = cache.read(entry["id"])
    cursor = cache.source_status(provider.source_name, provider.account)["capture_state"]
    changed = b"From: sender@example.test\r\nSubject: changed\r\n\r\nChanged body"
    transport.messages["m0"].update(raw=base64.urlsafe_b64encode(changed).decode(), historyId="100001")
    transport.history_id = "100001"
    transport.errors["raw", "m0"] = 429
    transport.member_requests.clear()
    failed = archive.backup(provider, active_downloads=True)
    assert not failed["active_complete"]
    assert failed["error_count"] == 1
    assert failed["success_count"] == 0
    assert transport.member_requests["raw", "m0"] == 3
    assert cache.read(entry["id"]) == original
    assert cache.source_status(provider.source_name, provider.account)["capture_state"] == cursor
    assert batch_retry_sleep.call_args_list == [call(1.0), call(2.0)]
    del transport.errors["raw", "m0"]
    recovered = archive.backup(provider, active_downloads=True)
    assert recovered["active_complete"]
    assert recovered["error_count"] == 0
    assert cache.read(entry["id"]) == changed
    assert cache.source_status(provider.source_name, provider.account)["capture_state"] != cursor


@pytest.mark.parametrize(
    "change",
    [{"id": "other"}, {"threadId": None}, {"labelIds": "INBOX"}, {"raw": None}, {"raw": "!bad!"}],
)
def test_malformed_content_batch_member_cannot_authorize_capture(change):
    transport = GmailTransport(3)
    transport.messages["m1"].update(change)
    messages = provider_for(transport).read_live_messages(list(transport.messages))
    assert isinstance(messages["m1"], LiveLookupError)
    assert isinstance(messages["m0"], LiveMessage)
    assert isinstance(messages["m2"], LiveMessage)


@pytest.mark.parametrize("revision", [None, 42, "", " ", "x", "12.5", "-1", "１２"])
def test_malformed_revision_is_rejected_in_metadata_content_and_single_reads(revision):
    transport = GmailTransport(1)
    transport.messages["m0"]["historyId"] = revision
    provider = provider_for(transport)
    assert not provider.list_live_messages().complete
    result = provider.read_live_messages(["m0"])
    assert isinstance(result["m0"], LiveLookupError)
    single = gmail()
    single._service.users().messages().get().execute.return_value["historyId"] = revision
    with pytest.raises(LiveLookupError, match="revision is malformed"):
        single.read_live_message("a")


def test_missing_revision_keeps_content_readable_without_authorizing_reuse():
    transport = GmailTransport(1)
    del transport.messages["m0"]["historyId"]
    provider = provider_for(transport)
    snapshot = provider.list_live_messages()
    assert snapshot.complete
    assert snapshot.messages[0].content_revision is None
    assert provider.read_live_messages(["m0"])["m0"].content_revision is None
    single = gmail()
    assert single.read_live_message("a").content_revision is None


@pytest.mark.parametrize("failure", [TimeoutError, ConnectionError, RuntimeError, HttpError, None])
def test_failed_content_batch_preserves_other_batches_and_never_implies_absence(failure):
    transport = GmailTransport(101)
    if failure:
        transport.fail_batch = 2
        transport.failure = (
            HttpError(MagicMock(status=404, reason="Not found"), b"private transport details")
            if failure is HttpError
            else failure("private transport details")
        )
    else:
        transport.omitted.add("m75")
    messages = provider_for(transport).read_live_messages(list(transport.messages))
    assert [key for key, value in messages.items() if isinstance(value, LiveMessage)] == [
        f"m{index}" for index in range(50)
    ] + ["m100"]
    assert all(isinstance(messages[f"m{index}"], LiveLookupError) for index in range(50, 100))
    if failure:
        assert all(messages[f"m{index}"].__cause__ is transport.failure for index in range(50, 100))
        assert all("private" not in str(messages[f"m{index}"]) for index in range(50, 100))
    assert transport.batch_sizes == [50, 50, 1]


@pytest.mark.parametrize(
    "failure", ["missing", "duplicate", "unexpected", "exception", TimeoutError, ConnectionError, RuntimeError]
)
@pytest.mark.parametrize("after_retry", [False, True])
def test_content_callback_failures_preserve_unambiguous_results(failure, after_retry, batch_retry_sleep):
    transport = GmailTransport(3)
    provider = provider_for(transport)
    attempts = []
    member_error = failure("private member details") if isinstance(failure, type) else None

    def new_batch(*, callback):
        requested = []
        attempts.append(requested)

        def execute():
            if after_retry and len(attempts) == 1:
                for message_id in requested:
                    error = HttpError(MagicMock(status=429, reason="Throttled"), b"{}") if message_id == "m1" else None
                    callback(message_id, transport.messages[message_id] if error is None else None, error)
                return
            for message_id in reversed(requested):
                if failure == "missing" and message_id == "m1":
                    continue
                if member_error and message_id == "m1":
                    callback(message_id, None, member_error)
                else:
                    callback(message_id, transport.messages[message_id], None)
            if failure == "exception":
                raise RuntimeError("private batch details")
            if failure == "duplicate":
                callback("m1", transport.messages["m1"], None)
            if failure == "unexpected":
                callback("other", transport.messages["m0"], None)

        batch = MagicMock()
        batch.add.side_effect = lambda request, request_id: requested.append(request_id)
        batch.execute.side_effect = execute
        return batch

    provider._service.new_batch_http_request = new_batch
    messages = provider.read_live_messages(list(transport.messages))
    assert isinstance(messages["m0"], LiveMessage)
    assert isinstance(messages["m2"], LiveMessage)
    expected = LiveLookupError if member_error or failure in {"missing", "duplicate"} else LiveMessage
    assert isinstance(messages["m1"], expected)
    if member_error:
        assert messages["m1"].__cause__ is member_error
        assert "private" not in str(messages["m1"])
    assert list(messages) == ["m0", "m1", "m2"]
    assert attempts == [["m0", "m1", "m2"]] + ([["m1"]] if after_retry else [])
    assert batch_retry_sleep.call_count == int(after_retry)


@pytest.mark.parametrize("include_labels", [True, False])
@pytest.mark.parametrize("failure", [TimeoutError, ConnectionError, RuntimeError, None])
def test_failed_content_catalog_never_uses_old_label_names(include_labels, failure, monkeypatch):
    transport = GmailTransport(1)
    provider = provider_for(transport, include_labels=include_labels)
    assert provider.read_live_messages(["m0"])["m0"].raw
    if failure:
        error = failure("private catalog details")

        def fail(*args, **kwargs):
            raise error

        # A plain function: googleapiclient reads request.credentials, which a MagicMock would invent.
        monkeypatch.setattr(transport, "request", fail)
    else:
        transport.catalog = {"labels": [{"id": "Label_1"}]}
    result = provider.read_live_messages(["m0"])
    assert isinstance(result["m0"], LiveLookupError)
    if failure:
        assert result["m0"].__cause__ is error
        assert "private" not in str(result["m0"])
    assert transport.batch_sizes == [1]


def test_empty_or_missing_id_requests_do_not_issue_content_reads():
    transport = GmailTransport(1)
    provider = provider_for(transport)
    assert provider.read_live_messages([]) == {}
    assert all(isinstance(value, LiveLookupError) for value in provider.read_live_messages(["", " "]).values())
    assert not transport.requests


def test_content_batch_interrupt_propagates_and_stops_later_reads():
    transport = GmailTransport(101)
    transport.fail_batch = 2
    transport.failure = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        provider_for(transport).read_live_messages(list(transport.messages))
    assert transport.batch_sizes == [50, 50]
