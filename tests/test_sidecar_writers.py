"""Commands that write label sidecars keep what they cannot read and what others change meanwhile."""

import os
import sqlite3
import threading
from contextlib import closing
from unittest.mock import Mock, patch

import pytest

from ownmail import commands, sidecar
from ownmail.archive import EmailArchive
from ownmail.database import ArchiveDatabase, set_db_labels
from ownmail.download_lock import SidecarLock
from tests.test_cleanup_prepare import legacy, prepare  # noqa: F401

ACCOUNT = "reader@example.com"
SERVER = ["INBOX", "Receipts"]
COMMANDS = ["rebuild", "sidecars", "relabel", "relabel server", "update-labels imap", "update-labels gmail"]


def make_archive(tmp_path, source_type="imap", count=2):
    """Save messages whose index entries have no labels."""
    source = {"name": "mail", "type": source_type, "account": ACCOUNT, "host": "imap.example.com"}
    archive = EmailArchive(tmp_path / "archive", {"sources": [source]})
    messages = []
    for number in range(count):
        path = archive.archive_dir / f"{number}.eml"
        path.write_bytes(b"From: a@example.com\r\nSubject: hi\r\n\r\nbody %d\r\n" % number)
        email_id = ArchiveDatabase.make_email_id(ACCOUNT, f"INBOX:{number}")
        archive.db.mark_downloaded(email_id, f"INBOX:{number}", path.name, content_hash=str(number), account=ACCOUNT)
        messages.append((email_id, path))
    return archive, messages


def run(archive, command):
    if command == "rebuild":
        commands.cmd_rebuild(archive, force=True)
    elif command == "sidecars":
        commands.cmd_rebuild(archive, only="sidecars")
    elif command.startswith("relabel"):
        provider = Mock()
        provider.scan_folder_membership.return_value = {f"INBOX:{number}": SERVER for number in range(300)}
        provider.uncertain_folders = []
        strategy = "server" if command.endswith("server") else "union"
        with patch("ownmail.providers.imap.ImapProvider", return_value=provider):
            commands.cmd_relabel(archive, strategy=strategy, apply=True)
    else:
        provider = Mock()
        provider.get_labels_for_message.return_value = SERVER
        with patch("ownmail.providers.gmail.GmailProvider", return_value=provider):
            commands.cmd_update_labels(archive)


def set_index(archive, email_id, labels):
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        set_db_labels(conn, email_id, labels)


@pytest.mark.parametrize("damage", ["no permission", "bad JSON", "broken link"])
@pytest.mark.parametrize("command", COMMANDS)
def test_unreadable_sidecar_is_kept_and_reported(tmp_path, capsys, command, damage):
    archive, messages = make_archive(tmp_path, "gmail_api" if command.endswith("gmail") else "imap")
    (_, damaged), (other_id, other) = messages
    path = sidecar.sidecar_path(damaged)
    if damage == "broken link":
        path.symlink_to("gone.json")
    else:
        path.write_bytes(b'{"labels": ["Mine"]}' if damage == "no permission" else b'{"labels": ["Mine"')
    if damage == "no permission":
        path.chmod(0)
        if os.access(path, os.R_OK):
            pytest.skip("This user can read every file")
    before = path.lstat()
    if command == "sidecars":
        set_index(archive, other_id, SERVER)

    run(archive, command)

    after = path.lstat()
    assert (after.st_ino, after.st_size, after.st_mtime_ns) == (before.st_ino, before.st_size, before.st_mtime_ns)
    assert "The label sidecar " in capsys.readouterr().out
    if command != "rebuild":  # It only writes the index
        expected = ["INBOX"] if command == "update-labels imap" else SERVER
        assert sidecar.read_labels(other) == expected


def overlap(monkeypatch, path, other):
    """Start another writer when the sidecar at `path` is about to be replaced, and give it time to get ahead."""
    write, threads, errors = sidecar.write_metadata, [], []

    def guarded():
        try:
            other()
        except Exception as error:
            errors.append(error)

    def write_late(eml_path, data):
        if eml_path == path and not threads:
            threads.append(threading.Thread(target=guarded))
            threads[0].start()
            threads[0].join(0.3)
        write(eml_path, data)

    monkeypatch.setattr(sidecar, "write_metadata", write_late)

    def finish():
        assert threads, "The sidecar was never written"
        threads[0].join(30)
        assert not threads[0].is_alive()
        return errors

    return finish


def add_proof(archive, path):
    """Change other metadata in the way that prepare-cleanup does."""
    with SidecarLock(archive.archive_dir):
        metadata = sidecar.read_metadata(path)
        sidecar.write_metadata(path, {**metadata, "confirmed": {"by": "test"}})


@pytest.mark.parametrize("command", ["sidecars", "relabel", "label edit"])
def test_overlapping_changes_are_both_kept(tmp_path, monkeypatch, command):
    archive, [(email_id, path)] = make_archive(tmp_path, count=1)
    sidecar.write_labels(path, ["Mine", "UNREAD"])
    finish = overlap(monkeypatch, path, lambda: add_proof(archive, path))

    if command == "label edit":
        archive.set_local_labels(email_id, ["Mine"])
    else:
        run(archive, command)

    assert finish() == []
    metadata = sidecar.read_metadata(path)
    assert metadata["confirmed"] == {"by": "test"}
    assert metadata["labels"] == (["Mine", "UNREAD", *SERVER] if command == "relabel" else ["Mine"])


@pytest.mark.parametrize("command", ["relabel", "update-labels imap", "update-labels gmail"])
def test_labels_edited_after_a_command_read_them_are_kept(tmp_path, monkeypatch, command):
    archive, [(_, path)] = make_archive(tmp_path, "gmail_api" if command.endswith("gmail") else "imap", count=1)
    update = sidecar.update_labels

    def edit_first(*args):
        sidecar.write_labels(path, ["Mine"])
        return update(*args)

    monkeypatch.setattr(sidecar, "update_labels", edit_first)
    run(archive, command)
    assert sidecar.read_labels(path) == (["Mine", *SERVER] if command == "relabel" else ["Mine"])


@pytest.mark.parametrize("move", ["trash", "delete"])
def test_moving_a_message_during_a_label_edit_leaves_no_stray_sidecar(tmp_path, monkeypatch, move):
    archive, [(email_id, path)] = make_archive(tmp_path, count=1)
    sidecar.write_labels(path, ["Old"])
    if move == "delete":
        archive.trash_email(email_id)
        path = archive.trash_dir / f"{email_id}.eml"
    action = archive.trash_email if move == "trash" else lambda key: archive.permanently_delete_emails([key])
    finish = overlap(monkeypatch, path, lambda: action(email_id))

    archive.set_local_labels(email_id, ["New"])

    assert finish() == []
    assert not path.exists()
    assert not sidecar.sidecar_path(path).exists()
    if move == "trash":
        assert sidecar.read_labels(archive.trash_dir / f"{email_id}.eml") == ["New"]


@pytest.mark.parametrize("command", ["relabel", "update-labels imap", "update-labels gmail"])
def test_message_moved_to_trash_during_a_command_gets_no_stray_sidecar(tmp_path, monkeypatch, capsys, command):
    archive, [(email_id, path)] = make_archive(tmp_path, "gmail_api" if command.endswith("gmail") else "imap", count=1)
    update = sidecar.update_labels

    def trash_first(*args):
        archive.trash_email(email_id)
        return update(*args)

    monkeypatch.setattr(sidecar, "update_labels", trash_first)
    run(archive, command)
    assert not sidecar.sidecar_path(path).exists()
    assert "missing or was moved" in capsys.readouterr().out


@pytest.mark.parametrize("command", ["sidecars", "relabel", "update-labels imap", "update-labels gmail"])
def test_long_command_lets_other_writers_in(tmp_path, monkeypatch, command):
    """A run that changes every message commits often enough for another process to write."""
    archive, messages = make_archive(tmp_path, "gmail_api" if command.endswith("gmail") else "imap", count=200)
    for _, path in messages if command in ("sidecars", "relabel") else ():
        sidecar.write_labels(path, ["INBOX"])
    load, seen, blocked = sidecar.load_labels, set(), []

    def write_meanwhile(path):
        seen.add(path)
        if len(seen) == 200 and not blocked:
            try:
                with closing(sqlite3.connect(archive.db.db_path, timeout=0)) as conn, conn:
                    conn.execute("INSERT OR REPLACE INTO sync_state VALUES ('other', 'process')")
                blocked.append(False)
            except sqlite3.OperationalError:
                blocked.append(True)
        return load(path)

    monkeypatch.setattr(sidecar, "load_labels", write_meanwhile)
    run(archive, command)
    assert blocked == [False]


def test_lock_file_is_only_at_the_archive_root(tmp_path):
    archive, [(email_id, path)] = make_archive(tmp_path, count=1)
    archive.set_local_labels(email_id, ["Work"])
    archive.trash_email(email_id)
    assert sorted(file.name for file in archive.trash_dir.iterdir()) == [f"{email_id}.eml", f"{email_id}.json"]


def test_prepare_cleanup_and_a_label_edit_are_both_kept(legacy, monkeypatch):  # noqa: F811
    archive, server, email_id, path = legacy
    finish = overlap(monkeypatch, path, lambda: archive.set_local_labels(email_id, ["Mine"]))

    assert prepare(archive, server)[0]["confirmed"] == 1

    assert finish() == []
    metadata = sidecar.read_metadata(path)
    assert metadata["labels"] == ["Mine"]
    assert metadata["confirmed"]["content_hash"]
