"""The live view with a server that adds warnings or flag updates to its search results."""

import pytest

from ownmail import capture
from ownmail.archive import EmailArchive
from ownmail.live import LiveLookupError
from ownmail.providers.live_imap import _message_id
from tests.test_imap_active_scope import capture_state, state_for
from tests.test_live_imap_batch import provider_for


def add_warnings(provider, *, hidden=(), no_data=False):
    """Warn on every search, and leave the hidden messages out. Some servers send no data for an empty result."""
    conn = provider._conn
    original = conn.uid

    def uid(command, *args):
        conn.untagged_responses.pop("NO", None)  # As imaplib does before each command
        status, data = original(command, *args)
        if command == "search":
            conn.untagged_responses["NO"] = [b"[ALERT] Look at your account"]
            data = [b" ".join(found for found in data[0].split() if int(found) not in hidden)]
            if no_data and data == [b""]:
                data = [None]
        return status, data

    conn.uid = uid
    conn.capability = lambda: ("OK", [b"IMAP4rev1"])

    def stop():
        conn.uid = original
        conn.untagged_responses.pop("NO", None)

    return stop


@pytest.mark.parametrize("no_data", [False, True])
def test_warned_search_without_the_message_keeps_the_cached_copy_and_its_capture(tmp_path, no_data):
    archive = EmailArchive(tmp_path / "archive")
    provider = provider_for({"INBOX": [1]})
    assert archive.backup(provider, active_downloads=True)["active_refreshed"] == 1
    saved = capture_state(archive, provider)
    assert capture.load(saved).excluded

    stop = add_warnings(provider, hidden={1}, no_data=no_data)
    result = archive.backup(provider, active_downloads=True)
    assert not result["active_complete"]
    assert len(archive.active_cache().list_entries(provider.source_name, provider.account)) == 1
    assert capture_state(archive, provider) == saved

    stop()
    provider._conn.folders["INBOX"] = []
    assert archive.backup(provider, active_downloads=True)["active_complete"]
    assert archive.active_cache().list_entries(provider.source_name, provider.account) == []


def test_only_the_messages_missing_from_a_warned_search_are_unconfirmed():
    provider = provider_for({"Projects": [1, 2]})
    add_warnings(provider, hidden={2})
    ids = [_message_id("Projects", "10", uid) for uid in [1, 2]]
    messages = provider.read_live_messages(ids)
    assert messages[ids[0]].raw.endswith(b"Body 1")
    assert isinstance(messages[ids[1]], LiveLookupError)


@pytest.mark.parametrize("gmail", [False, True])
def test_warned_search_keeps_a_pending_capture_and_reads_the_others(gmail):
    folder = "All Mail" if gmail else "Archive"
    provider = provider_for({folder: [1, 2, 3]}, gmail=gmail)
    provider._conn.attributes = {folder: r"\All"} if gmail else {}
    tokens = [f"gmail:{uid}" if gmail else _message_id(folder, "10", uid) for uid in [1, 2, 3]]
    saved = state_for(provider, {folder: 2}, excluded=tokens[:2])
    add_warnings(provider, hidden={1})
    snapshot = provider.list_live_messages(incremental=True, sync_state=saved)
    assert [message.identity_token for message in snapshot.messages] == tokens[1:]
    assert not snapshot.complete and snapshot.sync_state is None


@pytest.mark.parametrize("no_data", [False, True])
def test_account_that_warns_on_every_search_still_downloads(tmp_path, no_data):
    archive = EmailArchive(tmp_path / "archive")
    provider = provider_for({"INBOX": [11], "Archive": [1, 2], "Empty": []})
    add_warnings(provider, no_data=no_data)
    first = archive.backup(provider, active_downloads=True)
    assert first["success_count"] == 2 and first["active_complete"]

    provider._conn.folders["Archive"].append(3)
    second = archive.backup(provider, active_downloads=True)
    assert second["success_count"] == 1 and second["active_complete"]

    # A message that left Inbox cannot be told from one that the search missed. New mail still arrives.
    provider._conn.folders["INBOX"] = [12]
    provider._conn.folders["Archive"].append(4)
    third = archive.backup(provider, active_downloads=True)
    assert third["success_count"] == 1 and third["active_refreshed"] == 1
    assert not third["active_complete"]


def hide_folder(provider, name):
    """Leave a folder out of the folder list, and warn about it."""
    conn = provider._conn
    original = conn.list

    def list_folders():
        status, rows = original()
        conn.untagged_responses["NO"] = [b"Some folders could not be listed"]
        return status, [row for row in rows if not row.endswith(f'"{name}"'.encode())]

    conn.list = list_folders

    def stop():
        conn.list = original
        conn.untagged_responses.pop("NO", None)

    return stop


def test_warned_folder_list_keeps_the_cached_mail_of_a_missing_folder_and_reads_the_others(tmp_path):
    archive = EmailArchive(tmp_path / "archive")
    provider = provider_for({"INBOX": [11], "Archive": [1]})
    assert archive.backup(provider, active_downloads=True)["active_complete"]
    saved = capture_state(archive, provider)
    assert capture.load(saved).excluded

    stop = hide_folder(provider, "INBOX")
    provider._conn.folders["Archive"].append(2)
    result = archive.backup(provider, active_downloads=True)
    assert result["success_count"] == 1 and not result["active_complete"]
    assert len(archive.active_cache().list_entries(provider.source_name, provider.account)) == 1
    assert capture_state(archive, provider) == saved

    stop()
    provider._conn.folders["INBOX"] = []
    assert archive.backup(provider, active_downloads=True)["active_complete"]
    assert archive.active_cache().list_entries(provider.source_name, provider.account) == []


@pytest.mark.parametrize("saved", [False, True])
def test_message_of_a_folder_that_a_warned_list_lacks_is_unconfirmed(saved):
    provider = provider_for({"Projects": [1], "Archive": [2]})
    hide_folder(provider, "Projects")
    missing, listed = (
        ["Projects:1", "Archive:2"] if saved else [_message_id("Projects", "10", 1), _message_id("Archive", "10", 2)]
    )
    messages = (provider.read_saved_messages if saved else provider.read_live_messages)([missing, listed])
    assert isinstance(messages[missing], LiveLookupError)
    assert messages[listed].raw.endswith(b"Body 2")


def scheduled_account():
    provider = provider_for({"All Mail": [1, 2], "Scheduled": [1]}, gmail=True)
    provider._conn.attributes = {"All Mail": r"\All", "Scheduled": r"\Scheduled"}
    return provider, [_message_id("All Mail", "10", uid) for uid in [1, 2]]


def test_warned_search_cannot_make_a_scheduled_message_look_finished():
    provider, ids = scheduled_account()
    original = provider._conn.uid

    def uid(command, *args):
        hide = command == "search" and provider._conn.selected == "Scheduled"
        provider._conn.untagged_responses = {"NO": [b"Not all searched"]} if hide else {}
        return ("OK", [b""]) if hide else original(command, *args)

    provider._conn.uid = uid
    assert all(isinstance(message, LiveLookupError) for message in provider.read_live_messages(ids).values())


@pytest.mark.parametrize("when", ["opening", "search"])
def test_scheduled_folder_with_a_message_that_the_server_did_not_list_proves_nothing(when):
    provider, ids = scheduled_account()
    conn = provider._conn
    conn.folders["Scheduled"] = [] if when == "opening" else [2]
    select, search = conn.select, conn.uid

    def warned_select(folder, readonly):
        answer = select(folder, readonly)
        if when == "opening" and conn.selected == "Scheduled":
            conn.untagged_responses["NO"] = [b"Not all loaded"]
        return answer

    def uid(command, *args):
        conn.untagged_responses.pop("NO", None)  # As imaplib does before each command
        if when == "search" and command == "search" and conn.selected == "Scheduled":
            conn.untagged_responses["EXISTS"].append(b"2")  # The first message arrives
            conn.untagged_responses["NO"] = [b"Not all searched"]
        return search(command, *args)

    conn.select, conn.uid = warned_select, uid
    assert all(isinstance(message, LiveLookupError) for message in provider.read_live_messages(ids).values())


def test_gmail_account_that_warns_on_every_search_still_tells_scheduled_mail_apart():
    provider, ids = scheduled_account()
    add_warnings(provider)
    assert [message.state for message in provider.read_live_messages(ids).values()] == ["active", "eligible"]
    # Also when the message that was searched is not the one in the folder
    assert provider.read_live_message(ids[1]).state == "eligible"


@pytest.mark.parametrize("incremental", [False, True])
def test_flag_update_during_a_search_does_not_fail_the_next_metadata_read(incremental):
    provider = provider_for({"INBOX": [1, 2]})
    conn = provider._conn
    original = conn.uid

    def uid(command, *args):
        status, data = original(command, *args)
        if command == "search":
            conn.untagged_responses["FETCH"] = [rb"1 (UID 1 FLAGS (\Seen))"]
        else:
            data = conn.untagged_responses.pop("FETCH", []) + data  # As in imaplib
        return status, data

    conn.uid = uid
    snapshot = provider.list_live_messages(incremental=incremental)
    assert snapshot.complete
    assert [message.message_id for message in snapshot.messages] == [_message_id("INBOX", "10", uid) for uid in [1, 2]]
