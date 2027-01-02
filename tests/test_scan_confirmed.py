"""scan restores the server identity that prepare-cleanup confirmed for an older message."""

import hashlib
import os
import sqlite3
from contextlib import closing

import pytest

from ownmail import sidecar
from ownmail.archive import EmailArchive
from ownmail.cleanup import run_cleanup
from ownmail.cleanup_prepare import prepare_cleanup
from tests.test_cleanup import source
from tests.test_cleanup_prepare import Gmail, save_legacy
from tests.test_imap_cleanup import Mailbox, clean, connect, mail, refile
from tests.test_imap_cleanup import source as imap_source

IMAP_ACCOUNT = "reader@example.test"


def rows(archive):
    """The account, provider ID and file name of each message in the index."""
    with closing(sqlite3.connect(archive.db.db_path)) as conn:
        return sorted(conn.execute("SELECT account, provider_id, filename FROM emails").fetchall())


def rescan(archive, *sources):
    """Lose the index and register the files again."""
    archive.db.db_path.unlink()
    restored = EmailArchive(archive.archive_dir, {"sources": list(sources)})
    assert restored.scan_archive()["error_count"] == 0
    return restored


def name(archive, path):
    return str(path.relative_to(archive.archive_dir))


@pytest.fixture
def confirmed(tmp_path):
    """A Gmail message from before captures recorded their identity, confirmed by prepare-cleanup."""
    archive, server = EmailArchive(tmp_path / "archive"), Gmail()
    _, path = save_legacy(archive, server, "0")
    assert prepare_cleanup(archive.archive_dir, source(server), server)["confirmed"] == 1
    return archive, server, path


def test_confirmed_message_is_restored_and_accepted_by_cleanup(confirmed):
    archive, server, path = confirmed
    before = rows(archive)
    server.reads.clear()

    archive = rescan(archive, source(server))

    assert rows(archive) == before == [(server.account, "0", name(archive, path))]
    assert run_cleanup(archive.archive_dir, source(server), server, apply=True)["trashed"] == 1
    assert server.moves == ["0"]


def test_unconfirmed_message_is_still_registered_as_local(tmp_path):
    archive, server = EmailArchive(tmp_path / "archive"), Gmail()
    save_legacy(archive, server, "0")
    ((account, provider_id, _),) = rows(rescan(archive, source(server)))
    assert account != server.account
    assert provider_id.startswith("local:")


@pytest.mark.parametrize(
    "field,value",
    [
        ("source_name", "other"),
        ("source_name", None),
        ("account", "other@example.test"),
        ("provider_id", "0/1"),
        ("provider_id", "\ud800"),
        ("identity", "gmail:1"),
        ("content_hash", "0" * 64),
        ("labels_complete", False),
        ("moved_from", "abc123"),
    ],
)
def test_confirmation_that_cleanup_would_refuse_is_ignored(confirmed, field, value):
    archive, server, path = confirmed
    metadata = sidecar.read_metadata(path)
    metadata["confirmed"][field] = value
    sidecar.write_metadata(path, metadata)
    ((account, provider_id, _),) = rows(rescan(archive, source(server)))
    assert account != server.account
    assert provider_id.startswith("local:")


@pytest.mark.parametrize("change", ["contents", "folder", "config", "config account"])
def test_confirmation_for_another_file_or_configuration_is_ignored(confirmed, change):
    archive, server, path = confirmed
    sources = [source(server)]
    if change == "contents":
        path.write_bytes(path.read_bytes() + b"\nChanged locally")
    elif change == "folder":
        target = archive.archive_dir / "sources" / "local" / path.name
        target.parent.mkdir(parents=True)
        for file in (path, sidecar.sidecar_path(path)):
            file.rename(target.with_suffix(file.suffix))
    elif change == "config":
        sources = []
    else:
        sources[0]["account"] = "other@example.test"
    ((account, provider_id, _),) = rows(rescan(archive, *sources))
    assert account not in (server.account, "other@example.test")
    assert provider_id.startswith("local:")


@pytest.mark.parametrize("difference", ["contents", "Message-ID"])
def test_two_messages_with_the_same_confirmed_id_are_both_kept(confirmed, difference):
    archive, server, path = confirmed
    raw = path.read_bytes()
    if difference == "contents":
        raw = b"Subject: Another\nFrom: sender@example.test\n\nAnother body"
    else:
        raw = raw.replace(b"<0@example.test>", b"<another@example.test>")
    assert raw != path.read_bytes()
    _, other = save_legacy(archive, server, "1", raw=raw)
    proof = {**sidecar.read_metadata(path)["confirmed"], "content_hash": hashlib.sha256(raw).hexdigest()}
    sidecar.write_metadata(other, {**sidecar.read_metadata(other), "confirmed": proof})

    archive = rescan(archive, source(server))

    first, second = sorted([name(archive, path), name(archive, other)])
    found = {filename: (account, provider_id) for account, provider_id, filename in rows(archive)}
    assert found[first] == (server.account, "0")
    assert found[second][1].startswith("local:")


def test_scan_works_without_the_flag_that_refuses_links(confirmed, monkeypatch):
    archive, server, path = confirmed
    # As on Windows, which has neither the name nor the flags taken from it at import
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    monkeypatch.setattr("ownmail.cleanup_verify._OPEN_FLAGS", 0)
    assert rows(rescan(archive, source(server))) == [(server.account, "0", name(archive, path))]


def test_copied_file_with_its_sidecar_is_a_duplicate(confirmed):
    archive, server, path = confirmed
    copy = path.with_name("20240101_120000_zcopy.eml")
    copy.write_bytes(path.read_bytes())
    sidecar.write_metadata(copy, sidecar.read_metadata(path))
    assert rows(rescan(archive, source(server))) == [(server.account, "0", name(archive, path))]


def test_unreadable_sidecar_is_reported_and_kept(confirmed, capsys):
    archive, server, path = confirmed
    sidecar.sidecar_path(path).write_text("{broken")
    ((_, provider_id, _),) = rows(rescan(archive, source(server)))
    assert provider_id.startswith("local:")
    assert "The label sidecar is not valid JSON" in capsys.readouterr().out
    assert sidecar.sidecar_path(path).read_text() == "{broken"


@pytest.fixture
def mailbox():
    return Mailbox()


def older(archive, mailbox, subject, provider_id="{}:{}", folder="Archive"):
    raw = mail(subject)
    uid = mailbox.add(folder, raw)
    return save_legacy(archive, connect(mailbox), provider_id.format(folder, uid), labels=(folder,), raw=raw)[1]


def prepare_imap(archive, mailbox):
    provider = connect(mailbox)
    return prepare_cleanup(archive.archive_dir, imap_source(provider), provider)["confirmed"]


def rescan_imap(archive, mailbox):
    return rescan(archive, imap_source(connect(mailbox)))


def download(archive, mailbox):
    """Run a download that saves all mail."""
    assert archive.backup(connect(mailbox))["error_count"] == 0


def contents(archive):
    """The message files in the index."""
    return sorted((archive.archive_dir / filename).read_bytes() for _, _, filename in rows(archive))


@pytest.mark.parametrize("saved", ["{}:{}", "{}:{}@10"])
def test_imap_message_is_restored_and_not_stored_twice(tmp_path, mailbox, saved):
    archive = EmailArchive(tmp_path / "archive")
    path = older(archive, mailbox, "older", saved)
    assert prepare_imap(archive, mailbox) == 1

    archive = rescan_imap(archive, mailbox)

    assert rows(archive) == [(IMAP_ACCOUNT, "Archive:1@10", name(archive, path))]
    mailbox.add("Archive", mail("new"))
    download(archive, mailbox)
    assert contents(archive) == sorted([mail("older"), mail("new")])
    assert clean(archive, mailbox)[0]["trashed"] == 1


def test_restored_imap_id_does_not_hide_new_mail_in_a_rebuilt_folder(tmp_path, mailbox):
    archive = EmailArchive(tmp_path / "archive")
    older(archive, mailbox, "older")
    assert prepare_imap(archive, mailbox) == 1
    archive = rescan_imap(archive, mailbox)
    mailbox.folders["Archive"] = {1: (mail("new"), set())}
    mailbox.validity["Archive"] = "11"
    download(archive, mailbox)
    assert contents(archive) == sorted([mail("older"), mail("new")])


@pytest.mark.parametrize("saved", ["{}:{}", "{}:{}@10"])
def test_imap_message_that_was_moved_is_registered_as_local(tmp_path, mailbox, saved):
    archive = EmailArchive(tmp_path / "archive")
    older(archive, mailbox, "older", saved)
    refile(mailbox)
    assert prepare_imap(archive, mailbox) == 1
    archive = rescan_imap(archive, mailbox)
    ((account, provider_id, _),) = rows(archive)
    assert account != IMAP_ACCOUNT
    assert provider_id.startswith("local:")
    assert clean(archive, mailbox)[0]["trashed"] == 0
