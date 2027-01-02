"""Files and folders that hold mail are closed to other users and flushed before they count as saved."""

import errno
import os
import stat
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from ownmail import durable
from ownmail.archive import EmailArchive
from ownmail.download_lock import DownloadLock, ProcessLock, SidecarLock
from ownmail.export import export_mbox
from ownmail.file_access import make_private_folder
from ownmail.mcp_passkeys import PasskeyStore
from ownmail.providers.base import EmailProvider
from ownmail.yaml_util import load_yaml, save_yaml
from tests.test_live_sync import MailServer, message, sync

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Windows has no such modes and cannot flush a folder")

RAW = message("1").raw


@pytest.fixture(autouse=True)
def usual_umask():
    old = os.umask(0o022)
    yield
    os.umask(old)


@pytest.fixture
def archive(tmp_path):
    return EmailArchive(tmp_path / "archive")


class Mailbox(EmailProvider):
    """A provider with one message."""

    name = "test"
    source_name = "mail"
    account = "reader@example.test"

    def authenticate(self):
        pass

    def get_all_message_ids(self, *_args, **_kwargs):
        return ["1"]

    def get_current_sync_state(self):
        return None

    def get_new_message_ids(self, *_args, **_kwargs):
        return ["1"], None

    def download_message(self, _message_id):
        return RAW, ["INBOX"]


def download(archive, tmp_path):
    return archive.backup(Mailbox())["success_count"]


def capture(archive, tmp_path):
    return sync(archive, MailServer([message(state="eligible")]))["success_count"]


def import_file(archive, tmp_path):
    source = tmp_path / "source.eml"
    source.write_bytes(RAW)
    source.with_suffix(".json").write_text('{"labels": ["INBOX"]}')
    return archive.import_path(source)["imported_count"]


SAVES = pytest.mark.parametrize("save", [download, capture, import_file])


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def modes_below(root):
    found = {path: mode(path) for path in root.rglob("*")}
    return {value for path, value in found.items() if path.is_dir()}, {
        value for path, value in found.items() if path.is_file()
    }


@SAVES
def test_saved_mail_and_its_folders_are_private(archive, tmp_path, save):
    assert save(archive, tmp_path) == 1
    assert len(list(archive.archive_dir.rglob("*.eml"))) == 1
    assert modes_below(archive.archive_dir) == ({0o700}, {0o600})


def test_trash_folders_are_private(archive, tmp_path):
    download(archive, tmp_path)
    with archive.db._connect() as conn:
        (email_id,) = conn.execute("SELECT email_id FROM emails").fetchone()
    assert archive.trash_email(email_id)
    assert list(archive.trash_dir.rglob("*.eml"))
    assert modes_below(archive.archive_dir) == ({0o700}, {0o600})


def test_an_export_is_private(archive, tmp_path):
    download(archive, tmp_path)
    output = tmp_path / "mail.mbox"
    assert export_mbox(archive, output)[0] == 1
    assert mode(output) == 0o600


def test_an_existing_folder_keeps_its_mode(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o755)
    make_private_folder(shared / "a" / "b")
    assert [mode(folder) for folder in (shared, shared / "a", shared / "a" / "b")] == [0o755, 0o700, 0o700]


def test_folders_of_a_separate_index_are_private(archive):
    index = archive.archive_dir / "private" / "index"
    sign_in = archive.archive_dir / "sign-in" / "index"
    EmailArchive(archive.archive_dir, {"db_dir": str(index)})
    with PasskeyStore(archive.archive_dir, {"db_dir": str(sign_in)}).connect(create=True):
        pass
    assert {mode(folder) for folder in (index.parent, index, sign_in.parent, sign_in)} == {0o700}


@pytest.mark.parametrize("lock", [DownloadLock, SidecarLock])
def test_a_lock_creates_private_files(tmp_path, lock):
    with lock(tmp_path / "archive") as held:
        assert (mode(held.path), mode(held.path.parent)) == (0o600, 0o700)


def test_an_older_lock_file_becomes_private(tmp_path):
    path = tmp_path / "lock"
    path.touch(0o644)
    with ProcessLock(path):
        assert mode(path) == 0o600


@pytest.mark.parametrize("link", [Path.symlink_to, Path.hardlink_to])
def test_a_lock_leaves_the_mode_of_a_linked_file(tmp_path, link):
    other = tmp_path / "other"
    other.touch(0o644)
    path = tmp_path / "lock"
    link(path, other)
    with ProcessLock(path):
        assert mode(other) == 0o644


def test_a_lock_file_that_cannot_become_private_still_locks(tmp_path):
    path = tmp_path / "lock"
    path.touch(0o644)
    with patch("os.fchmod", side_effect=PermissionError(errno.EPERM, "Operation not permitted")), ProcessLock(path):
        assert mode(path) == 0o644


@pytest.fixture
def fsync_only(monkeypatch):
    """Flush folders as Linux does, because macOS does it in another way."""
    monkeypatch.setattr(durable, "sys", SimpleNamespace(platform="linux"))


@pytest.fixture
def flushed_before_row(monkeypatch, fsync_only):
    """Return a function that saves a message and lists the files that were flushed before its row."""

    def run(archive, tmp_path, save):
        events, before_rows = [], []
        create = archive.db.mark_downloaded

        def record_row(*args, **kwargs):
            before_rows.append(list(events))
            return create(*args, **kwargs)

        with monkeypatch.context() as patched:
            patched.setattr(os, "fsync", lambda descriptor: events.append(os.fstat(descriptor).st_ino))
            patched.setattr(archive.db, "mark_downloaded", record_row)
            assert save(archive, tmp_path) == 1
        (before_row,) = before_rows
        return before_row

    return run


def saved_files(archive):
    (path,) = archive.archive_dir.rglob("*.eml")
    return [item.stat().st_ino for item in (path, path.with_suffix(".json"), path.parent)]


@SAVES
def test_files_then_folder_are_flushed_before_the_row(archive, tmp_path, flushed_before_row, save):
    # Creating the folders flushes the ones above them first
    assert flushed_before_row(archive, tmp_path, save)[-3:] == saved_files(archive)


@SAVES
def test_files_of_an_interrupted_run_are_flushed_before_the_row(
    archive, tmp_path, monkeypatch, flushed_before_row, save
):
    save(archive, tmp_path)
    archive.db.db_path.unlink()
    reopened = EmailArchive(archive.archive_dir)
    exists = Path.exists
    # Since Python 3.14 a disk error also gives this answer
    monkeypatch.setattr(Path, "exists", lambda path, **kwargs: path.suffix != ".tmp" and exists(path, **kwargs))
    flushed = flushed_before_row(reopened, tmp_path, save)
    message_file, sidecar, folder = saved_files(reopened)
    assert {message_file, sidecar} <= set(flushed)
    assert flushed[-1] == folder


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Needs named pipes")
def test_a_capture_name_that_leads_to_a_pipe_is_not_opened(archive, tmp_path):
    capture(archive, tmp_path)
    archive.db.db_path.unlink()
    (path,) = archive.archive_dir.rglob("*.eml")
    path.unlink()
    os.mkfifo(tmp_path / "pipe")
    path.symlink_to(tmp_path / "pipe")
    with patch("ownmail.live_sync.flush_path") as flush:  # A real flush would wait for a writer
        assert capture(EmailArchive(archive.archive_dir), tmp_path) == 0
    flush.assert_not_called()


def test_windows_flushes_files_that_are_open_for_writing(tmp_path, monkeypatch, fsync_only):
    path = tmp_path / "file"
    path.write_bytes(RAW)
    windows = SimpleNamespace(
        **{**vars(os), "name": "nt", "open": MagicMock(side_effect=os.open), "fsync": MagicMock()}
    )
    monkeypatch.setattr(durable, "os", windows)  # Only there, because pathlib needs the real name
    durable.flush_path(tmp_path)
    windows.open.assert_not_called()
    durable.flush_path(path)
    windows.open.assert_called_once_with(path, os.O_RDWR)
    windows.fsync.assert_called_once()
    assert path.read_bytes() == RAW


@pytest.mark.parametrize("error", [errno.EINVAL, errno.ENOTSUP])
def test_a_file_system_that_cannot_flush_still_saves_mail(archive, tmp_path, monkeypatch, fsync_only, error):
    monkeypatch.setattr(os, "fsync", MagicMock(side_effect=OSError(error, os.strerror(error))))
    assert download(archive, tmp_path) == 1


@SAVES
@pytest.mark.parametrize("stage", [1, 2, 3], ids=["message", "sidecar", "folder"])
def test_a_disk_error_keeps_a_message_unsaved(archive, tmp_path, monkeypatch, fsync_only, save, stage):
    make_private_folder(archive.get_emails_dir("local" if save is import_file else "mail") / "2024" / "01")
    results = [None] * (stage - 1) + [OSError(errno.EIO, os.strerror(errno.EIO))]
    with monkeypatch.context() as patched:
        flush = MagicMock(side_effect=results)
        patched.setattr(durable, "_flush", flush)  # The cache has an fsync of its own
        assert save(archive, tmp_path) == 0
    assert flush.call_count == stage
    assert archive.db.get_email_count() == 0
    assert save(archive, tmp_path) == 1


@pytest.mark.parametrize("error", [errno.EBADF, errno.EROFS])
def test_a_share_that_cannot_flush_folders_is_used(tmp_path, monkeypatch, fsync_only, error):
    monkeypatch.setattr(os, "fsync", MagicMock(side_effect=OSError(error, os.strerror(error))))
    durable.flush_path(tmp_path)
    with open(tmp_path / "file", "w") as stream, pytest.raises(OSError, match=os.strerror(error)):
        durable.flush_file(stream)


def test_a_folder_that_cannot_be_read_takes_new_folders(tmp_path):
    parent = tmp_path / "parent"
    parent.mkdir()
    parent.chmod(0o300)
    try:
        make_private_folder(parent / "new")
        assert (parent / "new").is_dir()
    finally:
        parent.chmod(0o700)


def test_a_folder_whose_name_was_not_flushed_is_created_again(tmp_path, monkeypatch, fsync_only):
    flush = MagicMock(side_effect=[OSError(errno.EIO, os.strerror(errno.EIO)), None])
    monkeypatch.setattr(os, "fsync", flush)
    with pytest.raises(OSError, match=os.strerror(errno.EIO)):
        make_private_folder(tmp_path / "new")
    make_private_folder(tmp_path / "new")
    assert flush.call_count == 2


@pytest.mark.skipif(sys.platform != "darwin", reason="Only macOS has F_FULLFSYNC")
@pytest.mark.parametrize("error", [None, errno.ENOTSUP, errno.ENOTTY, errno.EIO])
def test_macos_empties_the_cache_of_the_drive(tmp_path, monkeypatch, error):
    import fcntl

    full_flush = MagicMock(side_effect=error and OSError(error, os.strerror(error)))
    monkeypatch.setattr(fcntl, "fcntl", full_flush)
    monkeypatch.setattr(os, "fsync", fsync := MagicMock())
    with pytest.raises(OSError, match=os.strerror(error)) if error == errno.EIO else nullcontext():
        durable.flush_path(tmp_path)
    assert full_flush.call_args.args[1] == fcntl.F_FULLFSYNC
    assert fsync.called == (error in (errno.ENOTSUP, errno.ENOTTY))


class TestConfigReplacement:
    @pytest.fixture
    def config(self, tmp_path):
        path = tmp_path / "config.yaml"
        path.write_text("# Keep this comment\narchive_root: mail\n")
        path.chmod(0o640)
        return path

    def test_an_interrupted_write_keeps_the_old_file(self, config):
        before = config.read_bytes()

        def stop(_data, stream):
            stream.write("archive_")
            raise KeyboardInterrupt

        with patch("ruamel.yaml.YAML.dump", side_effect=stop), pytest.raises(KeyboardInterrupt):
            save_yaml({"archive_root": "other"}, config)
        assert config.read_bytes() == before
        assert list(config.parent.iterdir()) == [config]

    def test_a_link_stays_a_link(self, config, tmp_path):
        link = tmp_path / "link.yaml"
        link.symlink_to(config.name)
        save_yaml(load_yaml(link) | {"sources": []}, link)
        assert link.is_symlink()
        assert load_yaml(config) == {"archive_root": "mail", "sources": []}

    @pytest.mark.parametrize("allowed", [True, False])
    def test_mode_and_possible_owner_are_kept(self, config, allowed):
        owner = config.stat()
        refused = PermissionError(errno.EPERM, "Operation not permitted")
        with patch("os.chown", side_effect=None if allowed else refused) as chown:
            save_yaml(load_yaml(config), config)
        assert [call.args[1:] for call in chown.call_args_list] == [(-1, owner.st_gid), (owner.st_uid, owner.st_gid)]
        assert mode(config) == 0o640
        assert config.read_text() == "# Keep this comment\narchive_root: mail\n"

    @pytest.mark.parametrize("before, after", [(0o640, 0o600), (0o644, 0o644)])
    def test_another_group_gets_no_access(self, config, monkeypatch, before, after):
        config.chmod(before)
        original = Path.stat

        def other_group(path, **kwargs):
            values = list(original(path, **kwargs))
            values[5] += 1
            return os.stat_result(values)

        with monkeypatch.context() as patched:
            patched.setattr(Path, "stat", other_group)
            patched.setattr(os, "chown", MagicMock(side_effect=PermissionError(errno.EPERM, "Operation not permitted")))
            save_yaml({"archive_root": "other"}, config)
        assert mode(config) == after

    def test_a_replaced_file_counts_as_saved(self, config):
        error = OSError(errno.EIO, os.strerror(errno.EIO))
        with patch("ownmail.yaml_util.flush_path", side_effect=error), patch.object(Path, "unlink", side_effect=error):
            save_yaml({"archive_root": "other"}, config)
        assert load_yaml(config) == {"archive_root": "other"}
