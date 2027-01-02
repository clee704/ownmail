"""Commands that write label sidecars keep what they cannot read and what others change meanwhile."""

import os
import sqlite3
from contextlib import closing
from unittest.mock import Mock, patch

import pytest

from ownmail import commands, sidecar
from ownmail.archive import EmailArchive
from ownmail.database import ArchiveDatabase, set_db_labels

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
