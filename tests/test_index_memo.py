"""Counts from the archive index are reused until the index changes."""

import sqlite3
from contextlib import closing
from unittest.mock import Mock

import pytest
from lxml import html

from ownmail.archive import EmailArchive
from ownmail.index_memo import IndexMemo
from tests.conftest import create_test_app


def write(path, value):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS note (value)")
        conn.execute("INSERT INTO note VALUES (?)", (value,))


@pytest.fixture(params=["WAL", "DELETE"])
def index(tmp_path, request):
    path = tmp_path / "index.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(f"PRAGMA journal_mode = {request.param}")
    write(path, 0)
    return path


def test_value_is_read_again_only_after_a_write(index):
    memo = IndexMemo(index)
    read = Mock(side_effect=range(10))
    assert [memo.get("count", read) for _ in range(3)] == [0, 0, 0]
    assert memo.get("other", lambda: "separate") == "separate"
    write(index, 1)
    assert [memo.get("count", read) for _ in range(2)] == [1, 1]
    with closing(sqlite3.connect(index)) as conn:
        conn.execute("SELECT * FROM note").fetchall()
    assert memo.get("count", read) == 1


def test_write_during_a_read_is_not_missed(index):
    memo = IndexMemo(index)

    def read():
        write(index, 1)
        return "before"

    assert memo.get("count", read) == "before"
    assert memo.get("count", lambda: "after") == "after"


def test_new_index_replaces_the_values_of_a_deleted_one(index):
    memo = IndexMemo(index)
    assert memo.get("count", lambda: "old") == "old"
    for path in index.parent.iterdir():
        path.unlink()
    write(index, 0)
    assert memo.get("count", lambda: "new") == "new"
    assert memo.get("count", lambda: "again") == "new"
    write(index, 1)
    assert memo.get("count", lambda: "changed") == "changed"


@pytest.mark.parametrize("content", [None, b"This file is no database, whatever its name says."])
def test_unreadable_index_keeps_nothing_and_is_not_created(tmp_path, content):
    path = tmp_path / "index.db"
    if content:
        path.write_bytes(content * 100)
    memo = IndexMemo(path)
    assert [memo.get("count", Mock(return_value=n)) for n in (1, 2)] == [1, 2]
    assert path.exists() is (content is not None)


def test_failed_read_is_repeated(index):
    memo = IndexMemo(index)
    with pytest.raises(sqlite3.OperationalError):
        memo.get("count", Mock(side_effect=sqlite3.OperationalError("locked")))
    assert memo.get("count", lambda: 1) == 1


def test_sidebar_follows_each_change_to_the_archive(tmp_path):
    archive = EmailArchive(tmp_path / "archive")
    (archive.archive_dir / "message.eml").write_bytes(b"From: a@example.com\nSubject: One\n\nText")
    with archive.db._connect() as conn:
        conn.execute(
            "INSERT INTO emails (email_id, provider_id, filename, content_hash) VALUES ('one', '1', 'message.eml', 'x')"
        )
    client = create_test_app(archive).test_client()

    def badges():
        tree = html.fromstring(client.get("/help").data)
        return {
            row.get("aria-label"): (row.xpath('string(.//*[@class="ownmail-sidebar-badge"])'))
            for row in tree.xpath('//nav[@id="ownmail-sidebar"]//a[.//*[@class="ownmail-sidebar-badge"]]')
        }

    assert badges() == {"Active": "0"}
    archive.db.set_labels_for_email("one", ["Receipts"])
    assert badges() == {"Active": "0", "Receipts": "1"}
    with archive.db._connect() as conn:
        conn.execute("UPDATE emails SET trashed_at = datetime('now')")
    assert badges() == {"Active": "0", "Trash in this archive": "1"}
