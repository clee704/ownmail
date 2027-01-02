"""Older owned copies qualify for cleanup only after Gmail confirms them."""

import hashlib
import sqlite3
from dataclasses import replace
from unittest.mock import Mock

import pytest

from ownmail import sidecar
from ownmail.archive import EmailArchive
from ownmail.cleanup import match_remote, run_cleanup
from ownmail.cleanup_prepare import prepare_cleanup
from ownmail.cleanup_verify import CleanupHold, UnconfirmedCopy, verify_local
from ownmail.commands import cmd_rebuild
from ownmail.database import ArchiveDatabase
from ownmail.live import LiveLookupError
from tests.test_cleanup import CleanupServer, files, source


class Gmail(CleanupServer):
    """Answer batch reads, and count the messages that were asked for."""

    live_batch_size = 2
    reads_labels = True
    follows_moves = False
    unread_folders = frozenset()

    def __init__(self, count=1):
        super().__init__(count)
        self.on_read = None

    def read_saved_messages(self, message_ids):
        if self.on_read:
            self.on_read(message_ids)
        self.reads.extend(message_ids)
        return {message_id: self.messages.get(message_id) for message_id in message_ids}


def save_legacy(archive, server, provider_id, *, labels=("Saved",), raw=None):
    """Save a message as versions before TASK-14.2 did: labels only, under an ordinary name."""
    raw = raw or server.messages[provider_id].raw
    digest = hashlib.sha256(raw).hexdigest()
    path = archive.get_emails_dir(server.source_name) / "2024" / "01" / f"20240101_120000_{digest[:12]}.eml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    sidecar.write_labels(path, list(labels))
    with sqlite3.connect(archive.db.db_path) as conn:
        assert archive._register_and_index(path, raw, provider_id, server.account, conn) == "imported"
    return ArchiveDatabase.make_email_id(server.account, provider_id), path


@pytest.fixture
def legacy(tmp_path):
    archive, server = EmailArchive(tmp_path / "archive"), Gmail()
    email_id, path = save_legacy(archive, server, "0")
    (archive.archive_dir / ".sidecar.lock").touch()  # Made by the first change of a sidecar
    return archive, server, email_id, path


def prepare(archive, server, **config):
    events = []
    result = prepare_cleanup(
        archive.archive_dir,
        {**source(server), **config},
        server,
        report=lambda email_id, status, reason, summary: events.append((email_id, status, reason)),
    )
    return result, events


def verify(archive, server, email_id):
    return verify_local(archive.archive_dir, source(server), email_id)


def test_confirmed_copy_becomes_eligible_and_only_its_sidecar_changes(legacy):
    archive, server, email_id, path = legacy
    assert run_cleanup(archive.archive_dir, source(server), server)["held"] == 1
    before = files(archive.archive_dir)
    metadata = sidecar.read_metadata(path)

    result, events = prepare(archive, server)

    assert (result["confirmed"], result["held"], result["errors"]) == (1, 0, 0)
    assert events == [(email_id, "confirmed", None)]
    after = files(archive.archive_dir)
    name = str(sidecar.sidecar_path(path).relative_to(archive.archive_dir))
    assert {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)} == {name}
    confirmed = sidecar.read_metadata(path)
    proof = confirmed.pop("confirmed")
    assert proof.pop("confirmed_at")
    assert proof == {
        "source_name": server.source_name,
        "account": server.account,
        "provider_id": "0",
        "identity": "gmail:0",
        "content_hash": hashlib.sha256(path.read_bytes()).hexdigest(),
        "labels_complete": True,
    }
    assert confirmed == metadata
    assert server.moves == []

    assert run_cleanup(archive.archive_dir, source(server), server)["eligible"] == 1
    assert run_cleanup(archive.archive_dir, source(server), server, apply=True)["trashed"] == 1
    assert server.moves == ["0"]


@pytest.mark.parametrize(
    "change,reason",
    [
        (None, "absent"),
        ({"raw": b"Subject: Changed\n\nBody"}, "contents"),
        ({"raw": None}, "contents"),
        ({"state": "active"}, "Active"),
        ({"state": "discarded"}, "discarded"),
        ({"state": "unknown"}, "unconfirmed"),
        ({"identity_token": "gmail:other"}, "identity"),
        ({"message_id": "other"}, "identity"),
    ],
)
def test_copy_that_gmail_does_not_confirm_stays_held(legacy, change, reason):
    archive, server, email_id, _ = legacy
    server.messages["0"] = change and replace(server.messages["0"], **change)
    before = files(archive.archive_dir)
    result, events = prepare(archive, server)
    assert (result["confirmed"], result["held"]) == (0, 1)
    assert reason in events[0][2]
    assert files(archive.archive_dir) == before
    with pytest.raises(UnconfirmedCopy):
        verify(archive, server, email_id)


def test_label_that_is_only_on_the_server_holds_until_the_user_adds_it(legacy):
    archive, server, email_id, path = legacy
    server.messages["0"] = replace(server.messages["0"], labels=("Saved", "Work", "Family"))
    before = files(archive.archive_dir)
    result, events = prepare(archive, server)
    assert result["held"] == 1
    assert events == [(email_id, "held", "Labels only on the server: Family, Work")]
    assert files(archive.archive_dir) == before

    assert archive.set_local_labels(email_id, ["Work", "Saved", "Family", "Mine"])
    assert prepare(archive, server)[0]["confirmed"] == 1
    assert sidecar.read_labels(path) == ["Work", "Saved", "Family", "Mine"]


@pytest.mark.parametrize("config", [{"exclude_labels": ["Newsletters"]}, {"include_labels": False}])
def test_label_that_new_captures_leave_out_is_still_missing(legacy, config):
    archive, server, email_id, _ = legacy
    server.messages["0"] = replace(server.messages["0"], labels=("Saved", "Newsletters"))
    _, events = prepare(archive, server, **config)
    assert events == [(email_id, "held", "Labels only on the server: Newsletters")]


def test_failed_message_does_not_stop_the_run_and_a_retry_reads_only_what_is_left(tmp_path):
    archive, server = EmailArchive(tmp_path / "archive"), Gmail(5)
    ids = {number: save_legacy(archive, server, number)[0] for number in server.messages}
    good = server.messages["3"]
    server.messages["3"] = LiveLookupError("Gmail live lookup failed")

    result, events = prepare(archive, server)
    assert (result["checked"], result["confirmed"], result["errors"]) == (5, 4, 1)
    assert [event for event in events if event[2]] == [(ids["3"], "error", "The server could not return this message")]

    server.messages["3"] = good
    server.reads.clear()
    result, _ = prepare(archive, server)
    assert (result["checked"], result["confirmed"], result["ready"], result["errors"]) == (5, 1, 4, 0)
    assert server.reads == ["3"]


@pytest.mark.parametrize("failure", ["server", "disk"])
def test_run_stops_when_every_message_of_a_batch_fails(tmp_path, monkeypatch, failure):
    archive, server = EmailArchive(tmp_path / "archive"), Gmail(6)
    for number in list(server.messages):
        save_legacy(archive, server, number)
        if failure == "server":
            server.messages[number] = LiveLookupError("Gmail live lookup failed")
    if failure == "disk":
        monkeypatch.setattr("ownmail.sidecar.os.rename", Mock(side_effect=OSError(28, "No space left on device")))
    result, events = prepare(archive, server)
    assert len(server.reads) == 2
    assert result["errors"] == 3
    assert events[-1] == (None, "error", "None of the last messages could be checked")


def test_damaged_index_entry_does_not_strand_the_copies_before_it(legacy):
    archive, server, email_id, _ = legacy
    with sqlite3.connect(archive.db.db_path) as conn:
        conn.execute(
            "INSERT INTO emails (email_id, filename, account) VALUES (?, 'damaged.eml', ?)",
            (b"damaged", server.account),
        )
    result, events = prepare(archive, server)
    assert events[0] == (None, "error", "Archive index contains an invalid message identity")
    assert events[1] == (email_id, "confirmed", None)
    assert (result["confirmed"], result["errors"]) == (1, 1)


def test_interrupted_run_keeps_confirmed_copies_and_continues(tmp_path):
    archive, server = EmailArchive(tmp_path / "archive"), Gmail(5)
    ids = {number: save_legacy(archive, server, number)[0] for number in server.messages}

    def stop(_message_ids):
        if len(server.reads) == 2:
            raise KeyboardInterrupt

    server.on_read = stop
    result, _ = prepare(archive, server)
    assert result["interrupted"] and result["confirmed"] == 2
    done = list(server.reads)
    for number in done:
        assert verify(archive, server, ids[number]).provider_id == number

    server.on_read = None
    server.reads.clear()
    result, _ = prepare(archive, server)
    assert (result["confirmed"], result["ready"], result["interrupted"]) == (3, 2, False)
    assert sorted(server.reads + done) == sorted(ids)


@pytest.mark.parametrize(
    "field,value",
    [
        ("source_name", "other"),
        ("account", "other@example.test"),
        ("provider_id", "1"),
        ("identity", "gmail:1"),
        ("content_hash", "0" * 64),
        ("labels_complete", False),
        ("labels_complete", 1),
    ],
)
def test_proof_of_another_copy_is_refused_and_can_be_replaced(legacy, field, value):
    archive, server, email_id, path = legacy
    prepare(archive, server)
    metadata = sidecar.read_metadata(path)
    metadata["confirmed"][field] = value
    sidecar.write_metadata(path, metadata)
    with pytest.raises(UnconfirmedCopy):
        verify(archive, server, email_id)
    assert run_cleanup(archive.archive_dir, source(server), server)["held"] == 1
    assert prepare(archive, server)[0]["confirmed"] == 1
    assert verify(archive, server, email_id).identity == "gmail:0"


@pytest.mark.parametrize("proof", [None, [], "yes", {}, {"labels_complete": True}])
def test_malformed_proof_is_refused(legacy, proof):
    archive, server, email_id, path = legacy
    sidecar.write_metadata(path, {**sidecar.read_metadata(path), "confirmed": proof})
    with pytest.raises(UnconfirmedCopy):
        verify(archive, server, email_id)


def test_changed_file_loses_its_proof(legacy):
    archive, server, email_id, path = legacy
    prepare(archive, server)
    changed = path.read_bytes() + b"\nChanged locally"
    path.write_bytes(changed)
    with sqlite3.connect(archive.db.db_path) as conn:
        conn.execute("UPDATE emails SET content_hash = ?", (hashlib.sha256(changed).hexdigest(),))
    with pytest.raises(UnconfirmedCopy):
        verify(archive, server, email_id)
    assert prepare(archive, server)[0]["held"] == 1


def test_label_edits_rebuild_and_trash_keep_the_proof(legacy):
    archive, server, email_id, path = legacy
    prepare(archive, server)
    proof = sidecar.read_metadata(path)["confirmed"]
    assert archive.set_local_labels(email_id, [])
    assert verify(archive, server, email_id).labels == ()
    assert archive.trash_email(email_id)
    assert archive.restore_email(email_id)
    sidecar.update_labels(archive.archive_dir, path, lambda saved: ["Saved", "UNREAD"])
    cmd_rebuild(archive, only="sidecars")
    cmd_rebuild(archive, force=True)
    assert sidecar.read_metadata(path)["confirmed"] == proof
    assert verify(archive, server, email_id).labels == ("Saved",)


def test_imported_mail_is_never_looked_up(legacy):
    archive, server, _, _ = legacy
    local_id, _ = save_legacy(archive, server, "local:<a@example.test>", raw=b"Subject: Imported\n\nBody")
    result, events = prepare(archive, server)
    assert server.reads == ["0"]
    assert (result["confirmed"], result["held"]) == (1, 1)
    assert (local_id, "held", "Legacy capture completeness is unverified and the message has no Gmail ID") in events


@pytest.mark.parametrize("change", ["index", "blank label", "no labels", "sidecar"])
def test_copy_with_damaged_local_records_is_never_looked_up(legacy, change):
    archive, server, _, path = legacy
    if change == "index":
        with sqlite3.connect(archive.db.db_path) as conn:
            conn.execute("UPDATE emails SET provider_id = '1'")
    elif change == "sidecar":
        sidecar.sidecar_path(path).unlink()
    else:
        sidecar.write_metadata(path, {"version": 1, "labels": [" "]} if change == "blank label" else {"version": 1})
    assert prepare(archive, server)[0]["held"] == 1
    assert server.reads == []


@pytest.mark.parametrize("change", ["trash", "file", "labels"])
def test_local_change_during_the_server_read_is_not_confirmed(legacy, change):
    archive, server, email_id, path = legacy

    def edit(_message_ids):
        if change == "trash":
            archive.trash_email(email_id)
        elif change == "file":
            path.write_bytes(b"Subject: Other\n\nBody")
        else:
            archive.set_local_labels(email_id, ["Mine"])

    server.on_read = edit
    result, _ = prepare(archive, server)
    assert (result["confirmed"], result["held"]) == (0, 1)
    if change == "labels":
        assert sidecar.read_labels(path) == ["Mine"]
    with pytest.raises(CleanupHold):
        verify(archive, server, email_id)


def test_label_edit_just_before_the_proof_is_saved_is_kept(legacy, monkeypatch):
    archive, server, email_id, path = legacy

    def compare_then_edit(owned, current):
        match_remote(owned, current)
        archive.set_local_labels(email_id, ["Mine"])

    monkeypatch.setattr("ownmail.cleanup_prepare.match_remote", compare_then_edit)
    result, events = prepare(archive, server)
    assert (result["confirmed"], events) == (0, [(email_id, "held", "Owned copy changed during verification")])
    assert sidecar.read_metadata(path) == {"version": 1, "labels": ["Mine"]}


def test_unsaved_proof_is_an_error_and_leaves_the_sidecar(legacy, monkeypatch):
    archive, server, _, _ = legacy
    before = files(archive.archive_dir)
    monkeypatch.setattr("ownmail.sidecar.os.rename", Mock(side_effect=OSError(28, "No space left on device")))
    result, events = prepare(archive, server)
    assert (result["confirmed"], result["errors"]) == (0, 1)
    assert events[0][1:] == ("error", "The proof could not be saved: No space left on device")
    assert files(archive.archive_dir) == before


@pytest.mark.parametrize("field", ["name", "account"])
def test_provider_of_another_source_stops_before_any_message_is_read(legacy, field):
    archive, server, _, _ = legacy
    result, events = prepare(archive, server, **{field: "other"})
    assert events == [(None, "error", "Provider does not match the configured source and account")]
    assert (result["checked"], server.reads) == (0, [])


def test_provider_that_reads_no_labels_cannot_confirm(legacy):
    archive, server, _, _ = legacy
    server.reads_labels = False
    result, events = prepare(archive, server)
    assert events == [(None, "error", "Provider does not read labels")]
    assert (result["checked"], server.reads) == (0, [])


def test_unverified_account_stops_before_any_message_is_read(legacy):
    archive, server, _, _ = legacy
    server.account_failure = LiveLookupError("Gmail cleanup account could not be verified")
    result, events = prepare(archive, server)
    assert events == [(None, "error", "Gmail cleanup account could not be verified")]
    assert (result["checked"], result["errors"], server.reads) == (0, 1, [])


def test_gmail_provider_sends_only_read_requests(tmp_path):
    from tests.test_live_providers import RAW, gmail

    archive, provider = EmailArchive(tmp_path / "archive"), gmail(["Label_1", "STARRED", "IMPORTANT"])
    provider._service.users().getProfile().execute.return_value = {"emailAddress": provider.account}
    save_legacy(archive, provider, "a", labels=["Projects"], raw=RAW)
    provider._service.reset_mock()
    config = {"name": provider.source_name, "account": provider.account, "type": "gmail_api"}
    assert prepare_cleanup(archive.archive_dir, config, provider)["confirmed"] == 1
    calls = {name for name, _, _ in provider._service.mock_calls}
    assert calls <= {
        "users",
        "users().getProfile",
        "users().getProfile().execute",
        "users().labels",
        "users().labels().list",
        "users().labels().list().execute",
        "users().messages",
        "users().messages().get",
        "users().messages().get().execute",
        "new_batch_http_request",
    }
    assert "users().messages().get().execute" in calls
