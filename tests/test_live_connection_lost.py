"""An Active refresh stops at the request on which the connection ends."""

import pytest

from ownmail.archive import EmailArchive
from ownmail.download_progress import FAILURE_REASONS, DownloadProgress
from ownmail.providers.base import ConnectionLost
from ownmail.providers.live_imap import _message_id
from tests.test_imap_active_scope import state_for
from tests.test_live_imap_batch import provider_for


class Commands(list):
    """The commands of a mailbox that ends the connection at one of them."""

    def __init__(self, last=None):
        self.last = last

    def append(self, command):
        super().append(command)
        if len(self) == self.last:
            raise ConnectionLost("The connection ended") from TimeoutError("timed out")


def gmail_provider(last=None):
    provider = provider_for({"All Mail": [1, 2, 3], "Later": [1]}, gmail=True)
    provider._conn.attributes = {"All Mail": "\\All", "Later": "\\Scheduled"}
    provider._conn.commands = Commands(last)
    return provider


@pytest.mark.parametrize(
    "operation",
    [
        lambda provider: provider.list_live_messages(),
        lambda provider: provider.list_live_messages(
            incremental=True, sync_state=state_for(provider, {"All Mail": 2}, excluded=["gmail:1"])
        ),
        lambda provider: provider.read_live_messages([_message_id("All Mail", "10", uid) for uid in (1, 2)]),
    ],
    ids=["full listing", "incremental listing", "reading"],
)
def test_no_request_follows_a_lost_connection(operation):
    provider = gmail_provider()
    operation(provider)
    count = len(provider._conn.commands)
    assert count > 5
    for last in range(1, count + 1):
        provider = gmail_provider(last)
        with pytest.raises(ConnectionLost):
            operation(provider)
        assert len(provider._conn.commands) == last


def test_the_messages_of_finished_folders_are_archived(tmp_path):
    archive = EmailArchive(tmp_path / "archive")
    provider = provider_for({"First": [1], "Second": [2], "Third": [3]})
    snapshot = provider.list_live_messages(incremental=True)
    listing = len(provider._conn.commands)
    ids = [message.message_id for message in snapshot.messages]
    # Reading lists the folders, then selects, searches and fetches in each
    provider._conn.commands = Commands(last=1 + 3 + 1)
    with pytest.raises(ConnectionLost) as error:
        provider.read_live_messages(ids)
    assert list(error.value.results) == ids[:1]

    # Before it reads, a refresh selects each folder and asks for the sizes
    provider._conn.commands = Commands(last=listing + 3 * 2 + 1 + 3 + 1)
    result = archive.backup(provider, active_downloads=True)
    assert result["success_count"] == result["error_count"] == 1
    assert result["failed_ids"] == ["source"]

    provider._conn.commands = []
    assert archive.backup(provider, active_downloads=True)["success_count"] == 2


def test_messages_without_a_state_check_are_not_archived():
    provider = gmail_provider()
    ids = [_message_id("All Mail", "10", 1), _message_id("Later", "10", 1)]
    provider._conn.commands = Commands(last=1 + 3 + 1)
    with pytest.raises(ConnectionLost) as error:
        provider.read_live_messages(ids)
    assert error.value.results == {}


@pytest.mark.parametrize("command", ["list", "size", "fetch"])
def test_a_lost_connection_keeps_the_cached_mail_and_the_cursor(tmp_path, command):
    archive = EmailArchive(tmp_path / "archive")
    provider = provider_for({"Archive": [1], "INBOX": [2]})
    assert archive.backup(provider, active_downloads=True)["active_complete"]
    cache = archive.active_cache()

    def saved():
        status = cache.source_status(provider.source_name, provider.account)
        return status["capture_state"], cache.list_entries()

    before = saved()
    assert before[0] and len(before[1]) == 1

    provider._conn.folders = {"Archive": [1, 3], "INBOX": []}
    complete = Commands()
    provider._conn.commands = complete
    provider.list_live_messages(incremental=True, sync_state=before[0])
    # Reading the new message selects its folder and asks for the size, then lists the folders, selects,
    # searches and fetches
    last = 1 if command == "list" else len(complete) + (2 if command == "size" else 6)
    provider._conn.commands = Commands(last)
    progress = DownloadProgress(tmp_path / "progress.json")
    result = archive.backup(provider, active_downloads=True, progress=progress)
    assert len(provider._conn.commands) == last
    assert provider._conn.commands[-1][0] == ("fetch" if command == "size" else command)
    assert result["error_count"] == progress.errors == 1
    assert not result["active_complete"]
    assert progress.failure_reason == FAILURE_REASONS["timeout"]
    assert saved() == before

    provider._conn.commands = []
    result = archive.backup(provider, active_downloads=True)
    assert result["active_complete"]
    assert result["success_count"] == 1
    assert cache.list_entries() == []
