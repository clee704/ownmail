"""Files and folders that hold mail are closed to other users and flushed before they count as saved."""

import errno
import os
import stat
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from ownmail import durable
from ownmail.archive import EmailArchive
from ownmail.download_lock import DownloadLock, ProcessLock, SidecarLock
from ownmail.export import export_mbox
from ownmail.file_access import make_private_folder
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


@pytest.mark.parametrize("lock", [DownloadLock, SidecarLock])
def test_a_lock_creates_private_files(tmp_path, lock):
    with lock(tmp_path / "archive") as held:
        assert (mode(held.path), mode(held.path.parent)) == (0o600, 0o700)


def test_an_older_lock_file_becomes_private(tmp_path):
    path = tmp_path / "lock"
    path.touch(0o644)
    with ProcessLock(path):
        assert mode(path) == 0o600


def test_a_lock_file_that_cannot_become_private_still_locks(tmp_path):
    path = tmp_path / "lock"
    path.touch(0o644)
    with patch("os.fchmod", side_effect=PermissionError(errno.EPERM, "Operation not permitted")), ProcessLock(path):
        assert mode(path) == 0o644


@SAVES
def test_files_then_folder_are_flushed_before_the_row(archive, tmp_path, monkeypatch, save):
    events = []
    monkeypatch.setattr(durable, "sys", SimpleNamespace(platform="linux"))  # macOS flushes folders in another way
    monkeypatch.setattr(os, "fsync", lambda descriptor: events.append(os.fstat(descriptor).st_ino))
    before_rows = []
    create = archive.db.mark_downloaded

    def record_row(*args, **kwargs):
        before_rows.append(list(events))
        return create(*args, **kwargs)

    monkeypatch.setattr(archive.db, "mark_downloaded", record_row)
    assert save(archive, tmp_path) == 1
    (path,) = archive.archive_dir.rglob("*.eml")
    (before_row,) = before_rows
    expected = [item.stat().st_ino for item in (path, path.with_suffix(".json"), path.parent)]
    # Creating the folders flushes the ones above them first
    assert before_row[-3:] == expected


@pytest.mark.parametrize("error, saved", [(errno.EINVAL, 1), (errno.ENOTSUP, 1), (errno.EIO, 0)])
def test_only_a_real_flush_error_keeps_a_message_unsaved(archive, tmp_path, monkeypatch, error, saved):
    def fail(_descriptor):
        raise OSError(error, os.strerror(error))

    make_private_folder(archive.get_emails_dir("mail"))  # An error here stops the run before the first message
    monkeypatch.setattr(durable, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(os, "fsync", fail)
    assert download(archive, tmp_path) == saved
    assert archive.db.get_email_count() == saved


@pytest.mark.skipif(sys.platform != "darwin", reason="Only macOS has F_FULLFSYNC")
@pytest.mark.parametrize("supported", [True, False])
def test_macos_empties_the_cache_of_the_drive(tmp_path, monkeypatch, supported):
    import fcntl

    calls = []

    def full_flush(_descriptor, command):
        calls.append(command)
        if not supported:
            raise OSError(errno.ENOTSUP, "Operation not supported")

    monkeypatch.setattr(fcntl, "fcntl", full_flush)
    monkeypatch.setattr(os, "fsync", lambda _descriptor: calls.append("fsync"))
    durable.flush_folder(tmp_path)
    assert calls == [fcntl.F_FULLFSYNC] + ([] if supported else ["fsync"])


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
