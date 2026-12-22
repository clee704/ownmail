"""The form of indexed text: what it must not match, and how an older index is replaced."""

import sqlite3
import sys
from contextlib import closing
from unittest.mock import patch

import pytest

from ownmail import cli
from ownmail.archive import EmailArchive
from ownmail.commands import cmd_rebuild, cmd_verify
from ownmail.database import ArchiveDatabase


def add(db, key, subject="", body=""):
    db.mark_downloaded(key, key, f"{key}.eml", email_date="2024-01-01T00:00:00+00:00")
    db.index_email(key, subject, "", "", "", body, "")


def found(db, query):
    return {row[0] for row in db.search(query, _raise_fts_errors=True)}


def test_every_prefix_of_a_word_finds_it(tmp_path):
    """One word for each kind of ending that the stemmer removes or changes."""
    words = """
        meeting stopped updated tented hinted formalled remembered noticed received serviced organized conditioned
        delayed queued volunteer approval topics organizer generator important payment preference emergency opinion
        discussion caribou mechanism security apologies securities agencies various careful awareness businesses
        available possible certificate executive organize electronically possibly extremely frequently seriously
        replies tried analysis annoyingly keyboard company relational digitization hopefulness invoices houses
    """.split()
    db = ArchiveDatabase(tmp_path)
    for word in words:
        add(db, word, body=word)
    missed = [
        (word[:length], word)
        for word in words
        for length in range(3, len(word) + 1)
        if word not in found(db, f"{word[:length]}*")
    ]
    assert missed == []


@pytest.mark.parametrize(
    "query,text",
    [
        # Guessing at endings would match these; copies of the words do not.
        ("within*", "with"),
        ("justin*", "just"),
        ("coin*", "co"),
        ("parti*", "part"),
        ("appli*", "apple"),
        # Letters that a mark distinguishes
        ("мой", "мои"),
        ("ガス", "カス"),
        ("ぱん", "はん"),
        # Characters in another order, or apart
        ("会議", "議会"),
        ("회의록", "회의 기록"),
        # A copy follows the text, where it must not complete a phrase
        ('"book meeting"', "meeting book"),
    ],
)
def test_similar_text_stays_apart(tmp_path, query, text):
    db = ArchiveDatabase(tmp_path)
    add(db, "message", body=text)
    assert found(db, query) == set()


def test_private_use_character_is_not_part_of_a_word(tmp_path):
    """Icon fonts use these characters, and one of them marks the copies."""
    db = ArchiveDatabase(tmp_path)
    add(db, "message", body="agenda\ue000")
    assert found(db, "agenda") == found(db, "agenda\ue000") == {"message"}


def test_lists_keep_the_original_spelling(tmp_path):
    db = ArchiveDatabase(tmp_path)
    add(db, "message", subject="Ｓtraße 会議", body="Meeting in Łódź")
    assert [(row[2], row[5]) for row in db.search("lodz")] == [("Ｓtraße 会議", "Meeting in Łódź")]


@pytest.fixture
def old_archive(tmp_path):
    """An archive whose index an older version wrote."""
    archive = EmailArchive(tmp_path / "archive", {})
    for key in ("first", "second"):
        source = tmp_path / f"{key}.eml"
        source.write_text(
            f"From: a@example.com\nSubject: {key}\nDate: Mon, 1 Jan 2024 10:00:00 +0000\n"
            f"Message-ID: <{key}@example.com>\nContent-Type: text/plain; charset=utf-8\n\n会議資料\n",
            encoding="utf-8",
        )
        assert archive.import_email(source, account="reader@example.org") == "imported"
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        conn.execute("DELETE FROM sync_state WHERE key = 'search_index'")
        conn.execute("INSERT INTO emails_fts(emails_fts) VALUES ('delete-all')")
        conn.execute("INSERT INTO emails_fts(rowid, body) SELECT rowid, '会議資料' FROM emails")
    return archive


def test_rebuild_replaces_an_older_index_once(old_archive, capsys):
    assert old_archive.db.has_outdated_index()
    assert found(old_archive.db, "資料") == set()
    cmd_rebuild(old_archive)
    assert "Indexing 2 emails" in capsys.readouterr().out
    assert not old_archive.db.has_outdated_index()
    assert len(found(old_archive.db, "資料")) == 2
    cmd_rebuild(old_archive)
    assert "already indexed" in capsys.readouterr().out


def test_partial_rebuild_leaves_an_older_index_marked(old_archive, capsys):
    cmd_rebuild(old_archive, pattern="*.eml")
    assert "already indexed" in capsys.readouterr().out
    assert old_archive.db.has_outdated_index()


def test_verify_reports_an_older_index(old_archive, capsys):
    cmd_verify(old_archive)
    output = capsys.readouterr().out
    assert "Search index written by an older version" in output
    assert "'ownmail rebuild'" in output
    cmd_rebuild(old_archive)
    capsys.readouterr()
    cmd_verify(old_archive)
    assert "All checks passed" in capsys.readouterr().out


@pytest.mark.parametrize("command", [["search", "first"], ["serve", "--no-browser"]], ids=["search", "serve"])
def test_commands_point_to_rebuild_for_an_older_index(old_archive, tmp_path, monkeypatch, capsys, command):
    (tmp_path / "config.yaml").write_text("archive_root: archive\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["ownmail", *command])
    with patch("ownmail.web.run_server"):
        cli.main()
        assert "Run 'ownmail rebuild'" in capsys.readouterr().out
        cmd_rebuild(old_archive)
        capsys.readouterr()
        cli.main()
        assert "Run 'ownmail rebuild'" not in capsys.readouterr().out
