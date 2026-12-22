"""Batch commands release their database handle and Ctrl-C handler on every exit path."""

import signal
import sqlite3
import sys
from contextlib import closing
from unittest.mock import MagicMock

import pytest

from ownmail import commands
from ownmail.archive import EmailArchive
from scripts import audit_encoding, repair_labels

RAW = (
    b"From: sender@example.test\r\nTo: reader@example.test\r\nSubject: Synthetic\r\n"
    b"Message-ID: <synthetic@example.test>\r\nDate: Mon, 15 Jan 2024 10:00:00 +0000\r\n\r\nBody\r\n"
)


class ConnectionTracker:
    """Record each opened connection and fail a chosen statement or commit."""

    def __init__(self, monkeypatch):
        self.connections = []
        self.fail_sql = None
        self.fail_commit = False
        tracker = self
        connect = sqlite3.connect

        class TrackedConnection(sqlite3.Connection):
            def execute(self, sql, *args):
                if tracker.fail_sql and sql.startswith(tracker.fail_sql):
                    raise sqlite3.OperationalError("synthetic statement failure")
                return super().execute(sql, *args)

            def commit(self):
                if tracker.fail_commit:
                    raise sqlite3.OperationalError("synthetic commit failure")
                super().commit()

        def tracked_connect(*args, **kwargs):
            connection = connect(*args, **kwargs, factory=TrackedConnection)
            self.connections.append(connection)
            return connection

        monkeypatch.setattr(sqlite3, "connect", tracked_connect)

    def assert_all_closed(self):
        assert self.connections
        for connection in self.connections:
            with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                connection.total_changes  # noqa: B018


@pytest.fixture
def archive(tmp_path):
    archive = EmailArchive(tmp_path / "archive")
    (archive.archive_dir / "tracked.eml").write_bytes(RAW)
    archive.db.mark_downloaded("tracked", "tracked", "tracked.eml", content_hash="hash")
    return archive


@pytest.fixture
def tracker(archive, monkeypatch):
    return ConnectionTracker(monkeypatch)


@pytest.fixture(autouse=True)
def restore_interrupt_handler():
    original = signal.getsignal(signal.SIGINT)
    yield
    signal.signal(signal.SIGINT, original)


def _provider(*message_ids):
    provider = MagicMock(account="reader@example.test", source_name="synthetic")
    provider.get_new_message_ids.return_value = (list(message_ids), None)
    provider.download_message.return_value = (RAW, [])
    return provider


def _download(archive):
    archive.backup(_provider("new"))


def _scan(archive):
    path = archive.archive_dir / "untracked.eml"
    path.write_bytes(RAW)
    archive._run_batch(
        [path], lambda filepath, conn: archive.register_scanned_email(filepath, conn=conn), "Scan", "New"
    )


BATCHES = {
    "download": _download,
    "scan": _scan,
    "rebuild": lambda archive: commands.cmd_rebuild(archive, only="index"),
    "dates": commands._populate_dates_only,
    "threads": lambda archive: commands.cmd_rebuild(archive, only="threads"),
}


@pytest.mark.parametrize("run", BATCHES.values(), ids=BATCHES.keys())
@pytest.mark.parametrize("failure", ["PRAGMA synchronous", "commit"])
def test_batch_releases_handle_and_interrupt_handler(archive, tracker, run, failure):
    handler = signal.getsignal(signal.SIGINT)
    if failure == "commit":
        tracker.fail_commit = True
    else:
        tracker.fail_sql = failure

    with pytest.raises(sqlite3.OperationalError, match="synthetic"):
        run(archive)

    tracker.assert_all_closed()
    assert signal.getsignal(signal.SIGINT) is handler
    assert archive._batch_conn is None


@pytest.mark.parametrize("run", BATCHES.values(), ids=BATCHES.keys())
def test_batch_restores_interrupt_handler_when_connecting_fails(archive, monkeypatch, run):
    handler = signal.getsignal(signal.SIGINT)
    connect = sqlite3.connect

    def refuse_batch_connection(*args, **kwargs):
        if signal.getsignal(signal.SIGINT) is not handler:
            raise sqlite3.OperationalError("synthetic connect failure")
        return connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", refuse_batch_connection)
    with pytest.raises(sqlite3.OperationalError, match="synthetic connect failure"):
        run(archive)
    assert signal.getsignal(signal.SIGINT) is handler


def test_label_reconciliation_closes_when_final_commit_fails(archive, tracker):
    tracker.fail_commit = True
    with pytest.raises(sqlite3.OperationalError, match="synthetic commit failure"):
        commands._reconcile_label_sidecars(archive)
    tracker.assert_all_closed()


@pytest.mark.parametrize("method", ["import_email", "register_scanned_email"])
def test_standalone_registration_closes_when_commit_fails(archive, tracker, tmp_path, method):
    path = (tmp_path if method == "import_email" else archive.archive_dir) / "new.eml"
    path.write_bytes(RAW)
    tracker.fail_commit = True
    with pytest.raises(sqlite3.OperationalError, match="synthetic commit failure"):
        getattr(archive, method)(path)
    tracker.assert_all_closed()


@pytest.mark.parametrize("method", ["import_email", "register_scanned_email"])
def test_registration_leaves_caller_connection_open_and_uncommitted(archive, tmp_path, method):
    path = (tmp_path if method == "import_email" else archive.archive_dir) / "new.eml"
    path.write_bytes(RAW)
    with closing(sqlite3.connect(archive.db.db_path)) as conn:
        assert getattr(archive, method)(path, conn=conn) == "imported"
        assert conn.in_transaction
        conn.rollback()
        assert conn.execute("SELECT COUNT(*) FROM emails").fetchone() == (1,)


def test_failed_batch_keeps_completed_work(archive, tracker):
    paths = [archive.archive_dir / name for name in ("first.eml", "second.eml")]
    for path in paths:
        path.write_bytes(RAW)

    def register(filepath, conn):
        if filepath == paths[1]:
            raise RuntimeError("synthetic batch failure")
        return archive.register_scanned_email(filepath, conn=conn)

    with pytest.raises(RuntimeError, match="synthetic batch failure"):
        archive._run_batch(paths, register, "Scan", "New")

    tracker.assert_all_closed()
    with archive.db._connect() as conn:
        assert conn.execute("SELECT filename FROM emails ORDER BY filename").fetchall() == [
            ("first.eml",),
            ("tracked.eml",),
        ]


@pytest.mark.parametrize("fail", [False, True])
def test_label_repair_closes_connection(archive, tracker, fail):
    tracker.fail_sql = "SELECT rowid" if fail else None
    if fail:
        with pytest.raises(sqlite3.OperationalError, match="synthetic statement failure"):
            repair_labels.repair(archive.archive_dir, archive.db.db_path)
    else:
        assert repair_labels.repair(archive.archive_dir, archive.db.db_path)["scanned"] == 1
    tracker.assert_all_closed()


def test_encoding_audit_closes_connection_when_query_fails(archive, tracker, tmp_path, monkeypatch):
    config = tmp_path / "config.yaml"
    config.write_text(f"archive_root: {archive.archive_dir}\n")
    monkeypatch.setattr(sys, "argv", ["audit_encoding.py", "--config", str(config)])
    monkeypatch.setattr(audit_encoding, "EmailArchive", lambda root, config: archive)
    tracker.fail_sql = "SELECT"
    with pytest.raises(sqlite3.OperationalError, match="synthetic statement failure"):
        audit_encoding.main()
    tracker.assert_all_closed()
