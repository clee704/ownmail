"""Trash, restore and permanent deletion act only on files of the archive."""

import re
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from ownmail import commands, sidecar
from ownmail.archive import EmailArchive, OutsideArchive
from ownmail.download_lock import LockHeld, SidecarLock
from ownmail.index_connection import connect_index
from tests.conftest import create_test_app

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def archive(tmp_path):
    return EmailArchive(tmp_path / "archive")


def add(archive, name, source="work"):
    """Archive one message with a sidecar, and return its ID and path."""
    path = archive.get_emails_dir(source) / f"{name}.eml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(f"Subject: {name}\r\n\r\n{name}\r\n".encode())
    sidecar.write_labels(path, [name])
    email_id = archive.db.make_email_id(source, name)
    archive.db.mark_downloaded(email_id, name, str(path.relative_to(archive.archive_dir)), account=source)
    return email_id, path


def entry(archive, email_id):
    with closing(sqlite3.connect(archive.db.db_path)) as conn:
        return conn.execute(
            "SELECT filename, original_filename, trashed_at FROM emails WHERE email_id = ?", (email_id,)
        ).fetchone()


def change(archive, email_id, **columns):
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        for column, value in columns.items():
            conn.execute(f"UPDATE emails SET {column} = ? WHERE email_id = ?", (value, email_id))


def lead_outside(archive, folder, kind):
    """Put a message and its sidecar outside `folder`, and return an index name that leads to the message."""
    outside = archive.archive_dir.parent / "outside"
    outside.mkdir()
    victim = outside / "victim.eml"
    victim.write_bytes(b"Subject: victim\r\n\r\n")
    sidecar.write_labels(victim, ["victim"])
    (archive.archive_dir / folder).mkdir(parents=True, exist_ok=True)
    if kind == "parent":
        return victim, f"{folder}/{'../' * (folder.count('/') + 2)}outside/victim.eml"
    if kind == "absolute":
        return victim, str(victim)
    if kind == "file link":
        (archive.archive_dir / folder / "link.eml").symlink_to(victim)
        return victim, f"{folder}/link.eml"
    (archive.archive_dir / folder / "linked").symlink_to(outside)
    return victim, f"{folder}/linked/victim.eml"


KINDS = ["parent", "absolute", "file link", "folder link"]
DELETIONS = {
    "delete forever": lambda archive, ids: archive.permanently_delete_emails(ids),
    "empty trash": lambda archive, ids: archive.empty_trash(),
    "expiry": lambda archive, ids: archive.auto_expire_trash(),
}


def test_delete_forever_keeps_a_message_that_is_not_in_trash(archive):
    kept, kept_path = add(archive, "kept")
    trashed, _ = add(archive, "trashed")
    archive.trash_email(trashed)

    assert archive.permanently_delete_emails([kept, trashed]) == 1

    assert kept_path.exists() and sidecar.read_labels(kept_path) == ["kept"]
    assert entry(archive, kept) == ("sources/work/kept.eml", None, None)
    assert entry(archive, trashed) is None
    assert not archive.trash_dir.exists() or not list(archive.trash_dir.iterdir())


@pytest.mark.parametrize("delete", DELETIONS.values(), ids=DELETIONS)
@pytest.mark.parametrize("kind", [*KINDS, "other folder"])
def test_deletion_skips_a_file_outside_trash_and_goes_on(archive, capsys, kind, delete):
    planted, _ = add(archive, "planted")
    good, _ = add(archive, "good", "home")
    for email_id in (planted, good):
        archive.trash_email(email_id)
    if kind == "other folder":
        _, victim = add(archive, "victim")
        name = str(victim.relative_to(archive.archive_dir))
    else:
        victim, name = lead_outside(archive, "trash", kind)
    change(archive, planted, filename=name, trashed_at="2001-01-01")
    change(archive, good, trashed_at="2001-01-02")
    before = entry(archive, planted)

    assert delete(archive, [planted, good]) == 1

    assert victim.exists() and sidecar.sidecar_path(victim).exists()
    assert (archive.archive_dir / name).exists()
    assert entry(archive, planted) == before
    assert entry(archive, good) is None
    assert not (archive.trash_dir / f"{good}.eml").exists()
    assert planted in capsys.readouterr().out


@pytest.mark.parametrize("target", ["outside", "archive/sources"])
def test_deletion_refuses_a_trash_folder_that_is_a_link(archive, target):
    email_id, _ = add(archive, "message")
    archive.trash_email(email_id)
    elsewhere = archive.archive_dir.parent / target / "bin"
    elsewhere.parent.mkdir(exist_ok=True)
    archive.trash_dir.rename(elsewhere)
    archive.trash_dir.symlink_to(elsewhere)

    assert archive.empty_trash() == 0
    assert (elsewhere / f"{email_id}.eml").exists()
    assert entry(archive, email_id) is not None


@pytest.mark.parametrize("kind", KINDS)
def test_trash_refuses_a_file_outside_the_archive(archive, kind):
    email_id, _ = add(archive, "message")
    victim, name = lead_outside(archive, "sources/work", kind)
    change(archive, email_id, filename=name)

    with pytest.raises(OutsideArchive):
        archive.trash_email(email_id)

    assert victim.exists() and sidecar.sidecar_path(victim).exists()
    assert (archive.archive_dir / name).exists()
    assert entry(archive, email_id) == (name, None, None)


@pytest.mark.parametrize("name", ["sources", "", "."])
def test_trash_refuses_a_folder(archive, name):
    email_id, path = add(archive, "message")
    change(archive, email_id, filename=name)
    with pytest.raises(OutsideArchive):
        archive.trash_email(email_id)
    assert path.exists()
    assert entry(archive, email_id) == (name, None, None)


@pytest.mark.parametrize("column", ["filename", "original_filename"])
@pytest.mark.parametrize("kind", ["parent", "absolute", "folder link"])
def test_restore_refuses_to_leave_the_archive(archive, column, kind):
    email_id, _ = add(archive, "message")
    archive.trash_email(email_id)
    victim, name = lead_outside(archive, "sources/work", kind)
    if column == "original_filename":
        victim.unlink()  # Nothing in the way
    change(archive, email_id, **{column: name})
    before = entry(archive, email_id)

    with pytest.raises(OutsideArchive):
        archive.restore_email(email_id)

    assert victim.exists() == (column == "filename")
    assert (archive.trash_dir / f"{email_id}.eml").exists()
    assert entry(archive, email_id) == before


def test_all_actions_work_when_the_archive_is_reached_through_a_link(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    archive = EmailArchive(tmp_path / "link")
    first, path = add(archive, "first")
    second, _ = add(archive, "second", "home")

    assert archive.trash_email(first) and archive.restore_email(first)
    assert path.exists()
    for email_id in (first, second):
        assert archive.trash_email(email_id)
    assert archive.permanently_delete_emails([first]) == 1
    assert archive.empty_trash() == 1
    assert not archive.trash_dir.exists()


def test_a_failed_entry_removal_keeps_the_files(archive):
    email_id, _ = add(archive, "message")
    archive.trash_email(email_id)
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        conn.execute("CREATE TRIGGER fail BEFORE DELETE ON emails BEGIN SELECT RAISE(ABORT, 'disk'); END")

    with pytest.raises(sqlite3.Error):
        archive.permanently_delete_emails([email_id])

    path = archive.trash_dir / f"{email_id}.eml"
    assert path.exists() and sidecar.sidecar_path(path).exists()


def test_the_next_run_finishes_an_interrupted_deletion(archive, monkeypatch):
    email_id, _ = add(archive, "message")
    archive.trash_email(email_id)
    path = archive.trash_dir / f"{email_id}.eml"
    with monkeypatch.context() as patch:
        # Ctrl-C after the message file is gone and before its sidecar is.
        patch.setattr("ownmail.archive.sidecar.sidecar_path", lambda path: (_ for _ in ()).throw(KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            archive.empty_trash()
    assert not path.exists()
    assert entry(archive, email_id)[2]

    assert archive.empty_trash() == 1
    assert entry(archive, email_id) is None
    assert not sidecar.sidecar_path(path).exists()


def test_the_reader_reports_messages_that_it_kept(archive):
    kept, kept_path = add(archive, "kept")
    trashed, _ = add(archive, "trashed")
    planted, _ = add(archive, "planted")
    archive.trash_email(trashed)
    client = create_test_app(archive).test_client()

    response = client.post("/delete-forever", data={"ids": f"{kept},{trashed},{trashed}"})
    assert (response.status_code, response.text) == (409, "1 of 2 messages were not deleted.")
    assert kept_path.exists()

    victim, name = lead_outside(archive, "sources/work", "parent")
    change(archive, planted, filename=name)
    assert client.post(f"/trash/{planted}").status_code == 409
    response = client.post("/trash-bulk", data={"ids": f"{planted},{kept}"})
    assert (response.status_code, response.text) == (409, "1 of 2 messages were not moved.")
    assert not kept_path.exists()

    change(archive, planted, trashed_at="2001-01-01", original_filename="sources/work/planted.eml")
    assert client.post(f"/restore/{planted}").status_code == 409
    response = client.post("/restore-bulk", data={"ids": f"{planted},{kept}"})
    assert (response.status_code, response.text) == (409, "1 of 2 messages were not moved.")
    assert kept_path.exists()

    response = client.post("/empty-trash")
    assert (response.status_code, response.text) == (409, "1 messages were not deleted.")
    assert victim.exists()


@pytest.mark.parametrize("failure", [PermissionError(13, "Permission denied"), LockHeld("held")])
def test_a_lock_that_cannot_be_taken_is_reported_for_each_message(archive, monkeypatch, capsys, failure):
    """Every action leaves the message alone, and goes on with the next one."""
    (first, first_path), (second, _), (third, _) = (add(archive, name) for name in ("first", "second", "third"))
    archive.trash_email(second)
    archive.trash_email(third)
    client = create_test_app(archive).test_client()
    take, failed = SidecarLock.__enter__, []

    def fail_once(lock):
        if not failed:
            failed.append(lock)
            raise failure
        return take(lock)

    monkeypatch.setattr(SidecarLock, "__enter__", fail_once)
    assert archive.permanently_delete_emails([second, third]) == 1
    assert entry(archive, second)[2] and (archive.trash_dir / f"{second}.eml").exists()
    assert second in capsys.readouterr().out

    failed.clear()
    assert client.post("/trash-bulk", data={"ids": first}).status_code == 409
    assert first_path.exists() and entry(archive, first)[2] is None
    failed.clear()
    assert commands._move_to_bin(archive, [SimpleNamespace(email_id=first)] * 2) == (1, 0)
    assert first in capsys.readouterr().out


def test_reconcile_goes_on_after_a_refused_message(archive, capsys):
    planted, _ = add(archive, "planted")
    good, _ = add(archive, "good")
    _, name = lead_outside(archive, "sources/work", "parent")
    change(archive, planted, filename=name)
    candidates = [SimpleNamespace(email_id=email_id) for email_id in (planted, good)]
    assert commands._move_to_bin(archive, candidates) == (1, 0)
    assert planted in capsys.readouterr().out


def test_an_index_connection_does_not_trust_its_schema(archive):
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        conn.execute("CREATE VIEW planted AS SELECT unsafe()")
    for options in ({}, {"uri": True}):
        database = f"{archive.db.db_path.as_uri()}?mode=ro" if options else archive.db.db_path
        with closing(connect_index(database, **options)) as conn:
            conn.create_function("unsafe", 0, lambda: 1)
            with pytest.raises(sqlite3.OperationalError, match="unsafe use"):
                conn.execute("SELECT * FROM planted")


def test_every_index_connection_uses_the_helper():
    """The sign-in store and the in-memory word list are not the index."""
    direct = {
        path.name
        for folder in ("ownmail", "scripts")
        for path in (ROOT / folder).rglob("*.py")
        if re.search(r"\bsqlite3\.connect\(", path.read_text(encoding="utf-8"))
    }
    assert direct == {"index_connection.py", "mcp_passkeys.py", "spelling.py"}
