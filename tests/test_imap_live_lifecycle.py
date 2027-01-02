"""IMAP state observations control the handoff from cache to owned files."""

import pytest

from ownmail import roles
from ownmail.archive import EmailArchive
from ownmail.providers.live_imap import _message_id
from tests.test_live_imap_batch import provider_for
from tests.test_live_providers import RAW, imap
from tests.test_live_sync import owned_rows, sync


def test_imap_pending_message_is_captured_only_after_submission(tmp_path):
    archive = EmailArchive(tmp_path / "archive")
    provider = imap("Sent", b"$SubmitPending $Submitted")
    pending = sync(archive, provider)
    assert pending["success_count"] == 0
    assert pending["active_refreshed"] == 1
    entry = archive.active_cache().list_entries()[0]
    assert entry["state"] == "active"
    assert roles.DRAFTS not in entry["roles"]
    assert owned_rows(archive) == []

    provider._conn.flags = b"$Submitted"
    submitted = sync(archive, provider)
    assert submitted["success_count"] == 1
    assert submitted["active_complete"]
    assert archive.active_cache().list_entries() == []
    email_id, filename = owned_rows(archive)[0]
    assert (archive.archive_dir / filename).read_bytes() == RAW
    assert archive.db.get_labels_for_email(email_id) == ["Sent"]
    assert len(archive.search("is:archived")) == 1


def test_imap_filed_message_checks_pending_state_again_before_capture(tmp_path):
    archive = EmailArchive(tmp_path / "archive")
    provider = imap("Projects")
    read = provider.read_live_messages

    def queue_before_read(message_ids):
        provider._conn.flags = b"$SubmitPending"
        return read(message_ids)

    provider.read_live_messages = queue_before_read
    result = sync(archive, provider)
    assert result["success_count"] == 0
    assert result["active_refreshed"] == 1
    assert owned_rows(archive) == []
    assert archive.active_cache().list_entries()[0]["state"] == "active"


def scheduled_account():
    """A Gmail account with a filed message and one set with Schedule send, which has no label, flag or folder."""
    provider = provider_for({"All Mail": [1, 2]}, gmail=True)
    provider._conn.attributes = {"All Mail": r"\All"}
    provider._conn.labels = {1: [], 2: []}
    provider._conn.scheduled = {2}
    return provider


def states(messages):
    return {message.identity_token: message.state for message in messages}


def download(archive, provider):
    """Download once, and return the UIDs of the messages saved so far and the state of each Active one."""
    result = archive.backup(provider, active_downloads=True)
    saved = {(archive.archive_dir / filename).read_bytes().split()[-1] for _, filename in owned_rows(archive)}
    return result, saved, {entry["identity"]: entry["state"] for entry in archive.active_cache().list_entries()}


def test_scheduled_gmail_message_is_active_in_each_listing_and_in_the_last_read():
    provider = scheduled_account()
    expected = {"gmail:1": "eligible", "gmail:2": "active"}
    assert states(provider.list_live_messages().messages) == expected
    assert states(provider.list_live_messages(incremental=True).messages) == expected
    ids = [_message_id("All Mail", "10", uid) for uid in [1, 2]]
    assert states(provider.read_live_messages(ids).values()) == expected


@pytest.mark.parametrize("outcome", ["sent", "cancelled", "deleted"])
def test_scheduled_gmail_message_is_saved_only_after_it_is_sent(tmp_path, outcome):
    archive = EmailArchive(tmp_path / "archive")
    provider = scheduled_account()
    for _ in range(2):
        result, saved, active = download(archive, provider)
        assert result["active_complete"]
        assert saved == {b"1"} and active == {"gmail:2": "active"}

    conn = provider._conn
    conn.scheduled.clear()
    if outcome == "sent":
        conn.labels[2] = [r"\Sent"]
    elif outcome == "cancelled":
        conn.flags[2] = r"\Draft"
    else:
        conn.folders["All Mail"].remove(2)
    result, saved, active = download(archive, provider)
    assert result["active_complete"]
    assert saved == ({b"1", b"2"} if outcome == "sent" else {b"1"})
    assert active == ({"gmail:2": "active"} if outcome == "cancelled" else {})
    assert [entry["roles"] for entry in archive.active_cache().list_entries()] == [[roles.DRAFTS]] * len(active)


@pytest.mark.parametrize("problem", ["refused", "second refused", "left out"])
@pytest.mark.parametrize("phase", ["listing", "last read"])
def test_unclear_scheduled_search_holds_the_gmail_message_for_the_next_download(tmp_path, problem, phase):
    archive = EmailArchive(tmp_path / "archive")
    provider = scheduled_account()
    conn = provider._conn
    original, read = conn.uid, provider.read_live_messages
    reading = False

    def uid(command, *args):
        status, data = original(command, *args)
        if command == "search" and "in:scheduled" in args[1] and reading == (phase == "last read"):
            if problem == "refused" or (problem == "second refused" and "NOT" not in args[1]):
                return "NO", [b"Try again"]
            data = [b" ".join(found for found in data[0].split() if found != b"2")]
        return status, data

    def last_read(message_ids):
        nonlocal reading
        reading = True
        try:
            return read(message_ids)
        finally:
            reading = False

    conn.uid, provider.read_live_messages = uid, last_read
    result, saved, active = download(archive, provider)
    assert not result["active_complete"]
    assert saved == (set() if problem == "refused" else {b"1"}) and active == {}

    conn.uid = original
    result, saved, active = download(archive, provider)
    assert result["active_complete"]
    assert saved == {b"1"} and active == {"gmail:2": "active"}


def test_gmail_message_scheduled_after_the_listing_is_saved_only_after_it_is_sent(tmp_path):
    archive = EmailArchive(tmp_path / "archive")
    provider = scheduled_account()
    conn, read = provider._conn, provider.read_live_messages
    conn.scheduled.clear()

    def schedule_before_read(message_ids):
        conn.scheduled.add(2)
        return read(message_ids)

    provider.read_live_messages = schedule_before_read
    for _ in range(2):
        result, saved, active = download(archive, provider)
        assert result["active_complete"]
        assert saved == {b"1"} and active == {"gmail:2": "active"}
        provider.read_live_messages = read

    conn.scheduled.clear()
    result, saved, active = download(archive, provider)
    assert result["active_complete"]
    assert saved == {b"1", b"2"} and active == {}


@pytest.mark.parametrize("change", ["cancelled", "renumbered"])
def test_gmail_message_that_stops_being_scheduled_during_the_last_read_is_held(tmp_path, change):
    archive = EmailArchive(tmp_path / "archive")
    provider = scheduled_account()
    conn = provider._conn
    original = conn.uid

    def uid(command, *args):
        answer = original(command, *args)
        if command == "fetch" and "BODY" in args[1]:
            conn.scheduled.clear()
            if change == "cancelled":
                conn.flags[2] = r"\Draft"
            else:  # The same UIDs now name other messages
                conn.untagged_responses["UIDVALIDITY"] = [b"11"]
        return answer

    conn.uid = uid
    result, saved, active = download(archive, provider)
    assert not result["active_complete"]
    assert saved == ({b"1"} if change == "cancelled" else set()) and active == {}
