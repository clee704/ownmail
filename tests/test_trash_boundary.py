"""Trash, restore and permanent deletion act only on files of the archive."""

import ast
import sqlite3
from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from ownmail import commands, sidecar
from ownmail.archive import EmailArchive, OutsideArchive
from ownmail.cli import cmd_download
from ownmail.download_lock import LockHeld, SidecarLock
from ownmail.index_connection import connect_index
from tests.conftest import create_test_app

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def archive(request, tmp_path, monkeypatch):
    if getattr(request, "param", "absolute") == "relative":
        monkeypatch.chdir(tmp_path)
        return EmailArchive(Path("archive"))
    return EmailArchive(tmp_path / "archive")


any_root = pytest.mark.parametrize("archive", ["absolute", "relative"], indirect=True)


def add(archive, name, source="work"):
    """Archive one message with a sidecar, and return its ID and path."""
    path = archive.get_emails_dir(source) / f"{name}.eml"
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = f"Subject: {name}\r\n\r\n{name}\r\n".encode()
    path.write_bytes(raw)
    sidecar.write_labels(path, [name])
    email_id = archive.db.make_email_id(source, name)
    archive.db.mark_downloaded(
        email_id, name, str(path.relative_to(archive.archive_dir)), sha256(raw).hexdigest(), source
    )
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
    assert entry(archive, kept) == (str(kept_path.relative_to(archive.archive_dir)), None, None)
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


def test_deletion_keeps_a_link_outside_that_leads_back_into_trash(archive):
    """Removing a link changes the folder that holds it."""
    planted, _ = add(archive, "planted")
    archive.trash_email(planted)
    victim, name = lead_outside(archive, "trash", "folder link")
    victim.unlink()
    victim.symlink_to(archive.trash_dir / f"{planted}.eml")
    change(archive, planted, filename=name)
    assert archive.permanently_delete_emails([planted]) == 0
    assert victim.is_symlink() and entry(archive, planted)


@pytest.mark.parametrize("name", ["sources", "", ".", "sources/folder.eml"])
def test_trash_refuses_a_folder(archive, name):
    email_id, path = add(archive, "message")
    (archive.archive_dir / "sources" / "folder.eml").mkdir()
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


@pytest.mark.parametrize("failure", ["RAISE(ABORT, 'refused')", "RAISE(IGNORE)"])
def test_an_entry_that_cannot_be_removed_keeps_its_files(archive, capsys, failure):
    bad, good = (add(archive, name)[0] for name in ("bad", "good"))
    for email_id in (bad, good):
        archive.trash_email(email_id)
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        conn.execute(
            f"CREATE TRIGGER fail BEFORE DELETE ON emails WHEN OLD.email_id = '{bad}' BEGIN SELECT {failure}; END"
        )

    assert archive.permanently_delete_emails([bad, good]) == 1

    path = archive.trash_dir / f"{bad}.eml"
    assert path.exists() and sidecar.sidecar_path(path).exists()
    assert entry(archive, bad)[2] and entry(archive, good) is None
    assert bad in capsys.readouterr().out


def fail_after(monkeypatch, archive, calls, error):
    """Let the write lock fail once `calls` messages have had it."""
    writing, taken = archive.db.writing, []

    def failing(conn=None):
        if conn is None:
            taken.append(conn)
            if len(taken) > calls:
                raise error
        return writing(conn)

    monkeypatch.setattr(archive.db, "writing", failing)
    return taken


def test_an_error_of_the_whole_index_ends_a_run_with_its_partial_result(archive, monkeypatch, capsys):
    ids = [add(archive, name)[0] for name in ("first", "second", "third")]
    client = create_test_app(archive).test_client()
    locked = sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        taken = fail_after(patch, archive, 1, locked)
        response = client.post("/trash-bulk", data={"ids": ",".join(ids)})
        assert (response.status_code, response.text) == (409, "2 of 3 messages were not moved.")
        assert len(taken) == 2
        assert client.post(f"/trash/{ids[1]}").status_code == 503
    capsys.readouterr()
    with monkeypatch.context() as patch:
        fail_after(patch, archive, 1, locked)
        candidates = [SimpleNamespace(email_id=email_id) for email_id in (ids[1], ids[2], ids[0])]
        assert commands._move_to_bin(archive, candidates) == (1, 0)
    output = capsys.readouterr().out
    assert f"{ids[2]}: database is locked" in output and "Not tried: 1 emails" in output

    archive.trash_email(ids[2])
    with monkeypatch.context() as patch:
        fail_after(patch, archive, 1, locked)
        assert archive.permanently_delete_emails(ids) == 1
    output = capsys.readouterr().out
    assert f"{ids[1]}: database is locked" in output and "Not tried: 1 email(s)" in output
    assert (archive.trash_dir / f"{ids[2]}.eml").exists()


def test_an_index_error_for_one_message_does_not_end_the_moves(archive, capsys):
    bad, good = (add(archive, name)[0] for name in ("bad", "good"))
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        conn.execute("UPDATE emails SET filename = CAST(x'ff' AS TEXT) WHERE email_id = ?", (bad,))
    client = create_test_app(archive).test_client()

    response = client.post("/trash-bulk", data={"ids": f"{bad},{good}"})
    assert (response.status_code, response.text) == (409, "1 of 2 messages were not moved.")
    assert entry(archive, good)[2]
    archive.restore_email(good)
    assert commands._move_to_bin(archive, [SimpleNamespace(email_id=email_id) for email_id in (bad, good)]) == (1, 0)
    assert bad in capsys.readouterr().out


@pytest.mark.parametrize("part", ["sidecar", "commit"])
def test_a_deletion_that_stops_halfway_is_reported_as_incomplete(archive, monkeypatch, capsys, part):
    email_id, _ = add(archive, "message")
    archive.trash_email(email_id)
    path = archive.trash_dir / f"{email_id}.eml"
    label_file = sidecar.sidecar_path(path)
    if part == "sidecar":
        label_file.unlink()
        label_file.mkdir()  # unlink fails
    else:
        writing = archive.db.writing

        @contextmanager
        def full_disk(conn=None):
            with writing(conn) as held:
                yield held
                if conn is None:
                    raise sqlite3.OperationalError("database or disk is full")

        monkeypatch.setattr(archive.db, "writing", full_disk)

    assert archive.permanently_delete_emails([email_id]) == 0

    output = capsys.readouterr().out
    assert "Message file deleted, but still listed in trash" in output and email_id in output
    assert "Not deleted" not in output
    assert not path.exists() and entry(archive, email_id)[2]


@any_root
@pytest.mark.parametrize("alias", ["same", "dot", "case", "accent", "kelvin sign", "linked folder"])
@pytest.mark.parametrize("delete", DELETIONS.values(), ids=DELETIONS)
def test_deletion_keeps_a_file_of_another_message(archive, capsys, delete, alias):
    planted, _ = add(archive, "planted")
    victim, _ = add(archive, "victim")
    for email_id in (planted, victim):
        archive.trash_email(email_id)
    path = (archive.trash_dir / f"{victim}.eml").rename(
        archive.trash_dir / ("kelvin.eml" if alias == "kelvin sign" else "caf\u00e9.eml")
    )
    sidecar.sidecar_path(archive.trash_dir / f"{victim}.eml").rename(sidecar.sidecar_path(path))
    name = {
        "same": f"trash/{path.name}",
        "dot": f"./trash/./{path.name}",
        "case": f"trash/{path.name.upper()}",
        "accent": "trash/cafe\u0301.eml",
        "kelvin sign": "trash/\u212aelvin.eml",
        "linked folder": f"bin/{path.name}",
    }[alias]
    if alias == "linked folder":
        (archive.archive_dir / "bin").symlink_to("trash")
    if not (archive.archive_dir / name).exists():
        pytest.skip("This disk takes the two names for different files")
    change(archive, victim, filename=f"trash/{path.name}")
    change(archive, planted, filename=name, trashed_at="2001-01-01")

    assert delete(archive, [planted]) == 0

    assert path.exists() and sidecar.sidecar_path(path).exists()
    assert entry(archive, planted) and entry(archive, victim)
    assert planted in capsys.readouterr().out


@any_root
@pytest.mark.parametrize("name", ["work/victim.eml", "WORK/VICTIM.EML"])
def test_moves_keep_a_file_of_another_message(archive, name):
    """A file that moves away with the wrong message would later be deleted with it."""
    planted, _ = add(archive, "planted")
    victim, path = add(archive, "victim")
    if not (archive.archive_dir / "sources" / name).exists():
        pytest.skip("This disk does not ignore case")
    change(archive, planted, filename=f"sources/{name}")
    with pytest.raises(OSError, match="Another message"):
        archive.trash_email(planted)

    change(archive, planted, trashed_at="2001-01-01", original_filename="sources/work/new.eml")
    with pytest.raises(OSError, match="Another message"):
        archive.restore_email(planted)
    assert path.exists() and entry(archive, planted)[2]


def test_a_planted_name_or_entry_does_not_stop_the_others(archive, capsys):
    long, unreadable, good = (add(archive, name)[0] for name in ("long", "unreadable", "good"))
    for email_id in (long, good):
        archive.trash_email(email_id)
    change(archive, long, filename=f"trash/{'a' * 60_000}.eml")
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        conn.execute("UPDATE emails SET filename = CAST(x'ff' AS TEXT) WHERE email_id = ?", (unreadable,))

    assert archive.permanently_delete_emails([long, good]) == 1
    assert long in capsys.readouterr().out


def test_expiry_keeps_a_message_that_was_trashed_again_after_it_was_listed(archive, monkeypatch, capsys):
    again, old = (add(archive, name)[0] for name in ("again", "old"))
    for email_id in (again, old):
        archive.trash_email(email_id)
        change(archive, email_id, trashed_at="2001-01-01")
    listed = archive.db.get_trashed_ids

    def list_then_move(days):
        rows = listed(days)
        archive.restore_email(again)
        archive.trash_email(again)
        return rows

    monkeypatch.setattr(archive.db, "get_trashed_ids", list_then_move)
    assert archive.auto_expire_trash() == 1
    assert (archive.trash_dir / f"{again}.eml").exists() and entry(archive, again)[2]
    assert entry(archive, old) is None
    assert again not in capsys.readouterr().out


def test_restore_needs_the_file_at_one_of_its_places(archive):
    email_id, path = add(archive, "message")
    archive.trash_email(email_id)
    trashed = archive.trash_dir / f"{email_id}.eml"
    before = entry(archive, email_id)
    aside = trashed.rename(archive.archive_dir / "aside")
    with pytest.raises(FileNotFoundError):
        archive.restore_email(email_id)
    assert entry(archive, email_id) == before

    aside.rename(path)  # As after a restore that stopped between the move and the commit
    assert archive.restore_email(email_id)
    assert path.exists() and entry(archive, email_id)[2] is None


@pytest.mark.parametrize(
    ("recorded", "reason"), [("keep", "has other content"), (None, "no stored hash"), ("", "no stored hash")]
)
def test_restore_takes_only_its_own_content_for_an_interrupted_move(archive, recorded, reason):
    """The Trash file can also be missing after a deletion that stopped halfway."""
    email_id, path = add(archive, "message")
    archive.trash_email(email_id)
    (archive.trash_dir / f"{email_id}.eml").unlink()
    path.write_bytes(b"Subject: someone else\r\n\r\n")
    if recorded != "keep":
        change(archive, email_id, content_hash=recorded)
    before = entry(archive, email_id)

    with pytest.raises(OSError, match=reason):
        archive.restore_email(email_id)
    assert entry(archive, email_id) == before
    assert path.read_bytes() == b"Subject: someone else\r\n\r\n"


@any_root
@pytest.mark.parametrize("action", ["trash", "restore"])
def test_a_move_does_not_take_the_name_of_a_message_whose_file_is_missing(archive, action):
    moving, path = add(archive, "moving")
    other, other_path = add(archive, "other")
    if action == "restore":
        archive.trash_email(moving)
        taken = "sources/work/moving.eml"
    else:
        taken = f"trash/{moving}.eml"
    other_path.unlink()
    change(archive, other, filename=taken)

    assert (archive.trash_email if action == "trash" else archive.restore_email)(moving)

    filename = entry(archive, moving)[0]
    assert "moved_" in filename and not Path(filename).is_absolute()
    moved = archive.archive_dir / filename
    assert moved.exists() and sidecar.read_labels(moved) == ["moving"]
    assert entry(archive, other)[0] == taken and not (archive.archive_dir / taken).exists()


@pytest.mark.parametrize("delete", ["empty trash", "expiry"])
def test_a_damaged_file_name_in_trash_does_not_stop_the_others(archive, capsys, delete):
    damaged, good = (add(archive, name)[0] for name in ("damaged", "good"))
    for email_id in (damaged, good):
        archive.trash_email(email_id)
        change(archive, email_id, trashed_at="2001-01-01")
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        conn.execute("UPDATE emails SET filename = CAST(x'ff' AS TEXT) WHERE email_id = ?", (damaged,))

    assert DELETIONS[delete](archive, []) == 1
    assert entry(archive, good) is None
    assert damaged in capsys.readouterr().out


def test_a_damaged_file_name_does_not_stop_windows(archive, monkeypatch):
    """Python on Windows decodes file names with surrogatepass, which refuses most bytes that are not UTF-8."""
    damaged, good = (add(archive, name)[0] for name in ("damaged", "good"))
    archive.trash_email(good)
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        conn.execute("UPDATE emails SET filename = CAST(x'ff' AS TEXT) WHERE email_id = ?", (damaged,))
    monkeypatch.setattr("os.fsdecode", lambda name: name.decode("utf-8", "surrogatepass"))
    assert archive.permanently_delete_emails([good]) == 1


def test_deletion_keeps_a_file_that_cannot_be_compared(archive, monkeypatch, capsys):
    planted, victim = (add(archive, name)[0] for name in ("planted", "victim"))
    for email_id in (planted, victim):
        archive.trash_email(email_id)
    change(archive, planted, filename=f"trash/{victim}.eml")
    looked = []

    def fail(*paths):
        looked.append(paths)
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr("ownmail.archive.is_same_file", fail)
    assert archive.permanently_delete_emails([planted]) == 0
    assert looked and (archive.trash_dir / f"{victim}.eml").exists()
    assert planted in capsys.readouterr().out


def test_an_interruption_before_the_file_is_gone_is_reported_as_not_deleted(archive, monkeypatch, capsys):
    email_id, _ = add(archive, "message")
    archive.trash_email(email_id)
    fail_after(monkeypatch, archive, 0, KeyboardInterrupt)
    with pytest.raises(KeyboardInterrupt):
        archive.permanently_delete_emails([email_id])
    output = capsys.readouterr().out
    assert "Not deleted from trash: 1" in output and f"{email_id}: interrupted" in output
    assert (archive.trash_dir / f"{email_id}.eml").exists()


def test_trash_does_not_change_an_entry_without_a_file(archive):
    email_id, _ = add(archive, "message")
    change(archive, email_id, filename=None)
    assert not archive.trash_email(email_id)
    assert entry(archive, email_id) == (None, None, None)


@pytest.mark.parametrize("target", ["outside", "archive/sources"])
def test_trash_refuses_a_trash_folder_that_is_a_link(archive, target):
    """Otherwise the message could go to Trash, and no deletion would remove it again."""
    email_id, path = add(archive, "message")
    elsewhere = archive.archive_dir.parent / target / "bin"
    elsewhere.mkdir(parents=True)
    archive.trash_dir.symlink_to(elsewhere)
    with pytest.raises(OutsideArchive):
        archive.trash_email(email_id)
    assert path.exists() and not list(elsewhere.iterdir())
    assert entry(archive, email_id)[2] is None


@pytest.mark.parametrize("opened", ["absolute", "relative", "linked"])
@pytest.mark.parametrize(
    "name",
    [
        None,
        b"sources/work/a.eml",
        "sources/work/a\0b.eml",
        "sources/a\0b/c.eml",
        "sources/work/a.eml\0.eml",
        "",
        ".",
        "..",
        "sources/work",
        "sources/work/folder.eml",
        "sources/work/link.eml",
        "sources/work/dangling.eml",
        "{root}/sources/work/taken.eml",
        "{root}/sources/work/free.eml",
    ],
)
def test_restore_refuses_a_name_that_no_message_can_get(tmp_path, monkeypatch, opened, name):
    root = tmp_path / "archive"
    root.mkdir()
    (tmp_path / "linked").symlink_to(root)
    monkeypatch.chdir(root)
    archive = EmailArchive({"absolute": root, "relative": Path("."), "linked": tmp_path / "linked"}[opened])
    email_id, path = add(archive, "message")
    (path.parent / "folder.eml").mkdir()
    (path.parent / "taken.eml").write_bytes(b"taken")
    (tmp_path / "victim.eml").write_bytes(b"victim")
    (path.parent / "link.eml").symlink_to(tmp_path / "victim.eml")
    (path.parent / "dangling.eml").symlink_to(tmp_path / "missing.eml")
    assert archive.trash_email(email_id)
    change(archive, email_id, original_filename=name.format(root=root) if isinstance(name, str) else name)
    before = entry(archive, email_id)

    with pytest.raises(OutsideArchive):
        archive.restore_email(email_id)
    response = create_test_app(archive).test_client().post("/restore-bulk", data={"ids": email_id})

    assert (response.status_code, response.text) == (409, "1 of 1 messages were not moved.")
    assert (root / "trash" / f"{email_id}.eml").exists()
    assert entry(archive, email_id) == before
    assert not list(root.rglob("moved_*"))


def test_a_move_that_fails_leaves_no_empty_folder(archive, monkeypatch):
    email_id, path = add(archive, "message")
    archive.trash_email(email_id)
    path.write_bytes(b"taken")
    monkeypatch.setattr(Path, "rename", lambda *_: (_ for _ in ()).throw(PermissionError(13, "Permission denied")))
    with pytest.raises(PermissionError):
        archive.restore_email(email_id)
    assert (archive.trash_dir / f"{email_id}.eml").exists() and path.read_bytes() == b"taken"
    assert not list(archive.archive_dir.rglob("moved_*"))


def test_trash_refuses_an_id_that_leads_out_of_the_trash_folder(archive):
    email_id, path = add(archive, "message")
    planted = "../sources/work/evil"
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        conn.execute("UPDATE emails SET email_id = ?", (planted,))
    with pytest.raises(OutsideArchive):
        archive.trash_email(planted)
    assert path.exists() and not (path.parent / "evil.eml").exists()
    assert entry(archive, planted)[2] is None


@pytest.mark.parametrize("stop", [KeyboardInterrupt, RuntimeError])
def test_a_run_that_is_stopped_still_lists_what_it_kept(archive, monkeypatch, capsys, stop):
    refused, good, halfway, last = (add(archive, name)[0] for name in ("refused", "good", "halfway", "last"))
    _, name = lead_outside(archive, "sources/work", "parent")
    change(archive, refused, filename=name)
    candidates = [SimpleNamespace(email_id=email_id) for email_id in (refused, good, halfway, last)]
    with monkeypatch.context() as patch:
        fail_after(patch, archive, 2, stop)
        with pytest.raises(stop):
            commands._move_to_bin(archive, candidates)
    output = capsys.readouterr().out
    assert refused in output and "Stopped early. Moved: 1. Not tried: 1 emails" in output

    for email_id in (halfway, last):
        archive.trash_email(email_id)
    change(archive, refused, trashed_at="2001-01-01")
    sidecar_path = sidecar.sidecar_path

    def stop_halfway(path):
        if halfway in path.name:
            raise stop
        return sidecar_path(path)

    monkeypatch.setattr("ownmail.archive.sidecar.sidecar_path", stop_halfway)
    with pytest.raises(stop):
        archive.permanently_delete_emails([refused, good, halfway, last])
    output = capsys.readouterr().out
    assert f"{refused}: " in output and f"{halfway}: interrupted" in output
    assert "Stopped early. Deleted: 1. Not tried: 1 email(s)" in output


@pytest.mark.parametrize("start", ["download", "serve"])
def test_a_start_reports_an_expiry_that_stopped(archive, monkeypatch, capsys, start):
    def fail(*_):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(archive.db, "get_trashed_ids", fail)
    if start == "serve":
        create_test_app(archive)
    else:
        # A source of an unknown type is skipped before any connection or saved password
        cmd_download(archive, {"sources": [{"name": "work", "type": "unknown", "account": "a@example.com"}]})
    assert "Could not finish deleting expired mail from trash: database is locked" in capsys.readouterr().out


@pytest.mark.parametrize("in_trash", [False, True])
@pytest.mark.parametrize(
    "name", ["ownmail.db", "ownmail.db-wal", "ownmail.db-shm", "ownmail.db-journal", ".sidecar.lock", "other.json"]
)
def test_only_message_files_are_moved_or_deleted(tmp_path, name, in_trash):
    """The index can be in any folder, even in trash, and label files belong to a message."""
    root = tmp_path / "archive"
    archive = EmailArchive(root, {"db_dir": str(root / "trash")} if in_trash else None)
    email_id, _ = add(archive, "message")
    path = archive.db.db_path.parent / name
    if name == "other.json":
        path.write_bytes(b"{}")
    before = path.stat().st_ino if path.exists() else None  # SQLite removes its own extra files
    filename = str(path.relative_to(root))

    change(archive, email_id, filename=filename)
    with pytest.raises(OutsideArchive):
        archive.trash_email(email_id)
    change(archive, email_id, trashed_at="2001-01-01", original_filename="sources/work/message.eml")
    assert archive.permanently_delete_emails([email_id]) == 0
    with pytest.raises(OutsideArchive):
        archive.restore_email(email_id)
    assert before is None or path.stat().st_ino == before

    source = root / "sources" / "work" / "message.eml"
    change(archive, email_id, filename=str(source.relative_to(root)), original_filename=filename)
    with pytest.raises(OutsideArchive):
        archive.restore_email(email_id)
    assert source.exists() and (before is None or path.stat().st_ino == before)


def test_bulk_moves_count_a_message_that_is_not_there(archive):
    email_id, _ = add(archive, "message")
    client = create_test_app(archive).test_client()
    for action in ("/trash-bulk", "/restore-bulk"):
        response = client.post(action, data={"ids": f"{email_id},unknown"})
        assert (response.status_code, response.text) == (409, "1 of 2 messages were not moved.")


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
    assert (response.status_code, response.text) == (409, "1 of 2 messages were not fully deleted.")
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
    assert (response.status_code, response.text) == (409, "1 messages were not fully deleted.")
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


def opens_sqlite_directly(source):
    """Tell whether a module calls sqlite3.connect, also through an alias or an imported name."""
    nodes = list(ast.walk(ast.parse(source)))
    modules = {
        alias.asname or "sqlite3"
        for node in nodes
        if isinstance(node, ast.Import)
        for alias in node.names
        if alias.name.split(".")[0] == "sqlite3"
    }
    return any(
        isinstance(node, ast.ImportFrom)
        and (node.module or "").split(".")[0] == "sqlite3"
        and any(alias.name in ("connect", "Connection", "dbapi2", "*") for alias in node.names)
        or isinstance(node, ast.Attribute)
        and node.attr == "connect"
        and ast.unparse(node.value).split(".")[0] in modules
        for node in nodes
    )


@pytest.mark.parametrize(
    "source",
    [
        "import sqlite3\nsqlite3.connect(path)",
        "def run():\n    import sqlite3 as sql\n    sql.connect(path)",
        "import sqlite3\nopen_index = sqlite3.connect",
        "import sqlite3.dbapi2 as db\ndb.connect(path)",
        "import sqlite3.dbapi2\nsqlite3.dbapi2.connect(path)",
        "from sqlite3 import connect as open_index",
    ],
)
def test_a_direct_connection_is_found(source):
    assert opens_sqlite_directly(source)


def test_every_index_connection_uses_the_helper():
    """The sign-in store and the in-memory word list are not the index."""
    direct = {
        path.name
        for folder in ("ownmail", "scripts")
        for path in (ROOT / folder).rglob("*.py")
        if opens_sqlite_directly(path.read_text(encoding="utf-8"))
    }
    assert direct == {"index_connection.py", "mcp_passkeys.py", "spelling.py"}
