"""The form of indexed text: what it must not match, and how an older index is replaced."""

import json
import sqlite3
import sys
import time
from contextlib import closing, suppress
from email.utils import parsedate_to_datetime
from unittest.mock import patch

import pytest

from ownmail import cli
from ownmail.active_cache import ActiveCache
from ownmail.archive import EmailArchive
from ownmail.commands import cmd_rebuild, cmd_verify
from ownmail.database import ArchiveDatabase, insert_search_text, reset_search_index
from ownmail.json_reads import search_document
from ownmail.parser import EmailParser
from ownmail.query import parse_query
from tests.conftest import create_test_app


def add(db, key, subject="", body="", sender="", recipients="", attachments=""):
    db.mark_downloaded(key, key, f"{key}.eml", email_date="2024-01-01T00:00:00+00:00")
    db.index_email(key, subject, sender, recipients, "", body, attachments)


def found(db, query):
    return {row[0] for row in db.search(query, _raise_fts_errors=True)}


def test_every_prefix_of_a_word_finds_it(tmp_path):
    """One word for each kind of ending that the stemmer removes or changes."""
    words = """
        meeting stopped updated tented hinted formalled remembered noticed received serviced organized conditioned
        delayed queued volunteer approval topics organizer generator important payment preference emergency opinion
        discussion caribou mechanism security apologies securities agencies various careful awareness businesses
        available possible certificate executive organize electronically possibly extremely frequently seriously
        sparingly meningitis peritonitis gypsydom πmeeting replies tried analysis annoyingly keyboard company relational digitization hopefulness invoices houses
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
        ("ขา", "ข้า"),
        ("ข้า", "ขา"),
        ("ประชุม", "ประชม"),
        ("ကို", "ကု"),
        # A copy follows the text, where it must not complete a phrase
        ('"book meeting"', "meeting book"),
        ("book-meet*", "meeting book"),
        # The letters of a sign are not a word
        ("tm", "Acme™"),
    ],
)
def test_similar_text_stays_apart(tmp_path, query, text):
    db = ArchiveDatabase(tmp_path)
    add(db, "message", body=text)
    assert found(db, query) == set()


def test_private_use_character_is_not_part_of_a_word(tmp_path):
    """Icon fonts use these characters, and one of them marks the copies."""
    db = ArchiveDatabase(tmp_path)
    add(db, "message", body="agenda\ue000 \ue001minutes")
    assert found(db, "agenda minutes") == found(db, "agenda\ue000") == {"message"}


def test_prefix_alternatives_combine_with_other_terms(tmp_path):
    db = ArchiveDatabase(tmp_path)
    for key, text in {
        "both": "payment received",
        "prefix": "payment",
        "word": "received",
        "sent": "paypal sent",
    }.items():
        add(db, key, subject=text)
    assert found(db, "received pay*") == found(db, "subject:pay* received") == {"both"}
    assert found(db, "pay* (received OR sent)") == {"both", "sent"}
    assert found(db, "received -pay*") == {"word"}
    assert found(db, "pay* -sent") == {"both", "prefix"}
    add(db, "tone", subject="ข้า payment")
    assert found(db, "subject:\u0e49 pay*") == {"tone"}


def test_star_in_an_excluded_phrase_is_literal(tmp_path):
    db = ArchiveDatabase(tmp_path)
    add(db, "message", body="meeting")
    assert found(db, '-"meetin*"') == {"message"}
    assert found(db, "-meetin*") == set()


def test_long_prefix_is_parsed_in_linear_time():
    started = time.process_time()
    parse_query("a" * 40_000 + "*")
    assert time.process_time() - started < 1


def test_lists_keep_the_original_spelling(tmp_path):
    db = ArchiveDatabase(tmp_path)
    add(db, "message", subject="Ｓtraße 会議", body="Meeting in Łódź")
    assert [(row[2], row[5]) for row in db.search("lodz")] == [("Ｓtraße 会議", "Meeting in Łódź")]


def test_old_words_do_not_find_a_message_indexed_again(tmp_path):
    db = ArchiveDatabase(tmp_path)
    add(db, "other", body="draft", recipients="ann@example.com")
    add(db, "message", body="draft", recipients="ann@example.com")
    db.set_labels_for_email("message", ["Work"])
    for body in ("second", "final"):
        db.index_email("message", "", "", "bob@example.com", "", body, "")
    assert found(db, "draft") == {"other"}
    assert found(db, "second") == set()
    assert found(db, "final") == found(db, "-draft") == {"message"}
    assert found(db, "label:Work") == found(db, "label:Work final to:bob@example.com") == {"message"}
    assert found(db, "to:ann@example.com") == {"other"}
    assert db.get_label_counts() == {"Work": 1}

    with closing(sqlite3.connect(db.db_path)) as conn, conn:
        conn.execute("DELETE FROM emails WHERE email_id = 'message'")
    add(db, "newcomer", body="hello")
    assert found(db, "final") == found(db, "second") == set()
    assert found(db, "hello") == {"newcomer"}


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


def test_partial_rebuild_leaves_an_older_index_marked(old_archive):
    with closing(sqlite3.connect(old_archive.db.db_path)) as conn, conn:
        first = conn.execute("SELECT email_id FROM emails WHERE subject = 'first'").fetchone()[0]
        conn.execute("UPDATE emails SET indexed_hash = NULL WHERE email_id = ?", (first,))
    cmd_rebuild(old_archive, pattern="*.eml")
    assert found(old_archive.db, "資料") == {first}
    assert old_archive.db.has_outdated_index()


def test_partial_rebuild_clears_old_words(old_archive):
    cmd_rebuild(old_archive)
    with closing(sqlite3.connect(old_archive.db.db_path)) as conn, conn:
        first, filename = conn.execute("SELECT email_id, filename FROM emails WHERE subject = 'first'").fetchone()
    old_archive.db.set_labels_for_email(first, ["Work"])
    path = old_archive.archive_dir / filename
    path.write_bytes(path.read_bytes().replace("会議資料".encode(), b"minutes"))
    cmd_rebuild(old_archive, pattern=filename, force=True)
    assert found(old_archive.db, "minutes") == found(old_archive.db, "label:Work") == {first}
    assert len(found(old_archive.db, "資料") - {first}) == len(found(old_archive.db, "資料")) == 1


def test_rebuild_includes_mail_added_just_before_the_reset(old_archive, tmp_path):
    source = tmp_path / "third.eml"
    source.write_text("From: a@example.com\nSubject: newcomer\nDate: Mon, 1 Jan 2024 10:00:00 +0000\n\nHi\n")

    def reset(conn):
        assert old_archive.import_email(source, account="reader@example.org") == "imported"
        reset_search_index(conn)

    with patch("ownmail.commands.reset_search_index", reset):
        cmd_rebuild(old_archive)
    assert len(found(old_archive.db, "newcomer")) == 1


def test_rebuild_retries_a_message_that_failed_partway(old_archive, capsys):
    def fail_first(conn, rowid, subject, *columns):
        if subject == "first":
            raise sqlite3.DataError("string or blob too big")
        insert_search_text(conn, rowid, subject, *columns)

    with patch("ownmail.commands.insert_search_text", fail_first):
        cmd_rebuild(old_archive)
    assert len(found(old_archive.db, "資料")) == 1
    capsys.readouterr()
    cmd_verify(old_archive)
    assert "1 emails missing metadata (not indexed)" in capsys.readouterr().out
    cmd_rebuild(old_archive)
    assert len(found(old_archive.db, "資料")) == 2


def test_rebuild_survives_a_write_by_another_process(old_archive):
    """Without sidecars, a rebuild reads labels from the database before it writes."""

    def write_elsewhere(date):
        with closing(sqlite3.connect(old_archive.db.db_path, timeout=0)) as conn, suppress(sqlite3.OperationalError):
            conn.execute("INSERT OR REPLACE INTO sync_state VALUES ('other', 'process')")
            conn.commit()  # Fails at once while the rebuild holds the write lock
        return parsedate_to_datetime(date)

    with (
        patch("ownmail.commands.sidecar.load_labels", return_value=None),
        patch("ownmail.commands.parsedate_to_datetime", side_effect=write_elsewhere) as parsed_dates,
    ):
        cmd_rebuild(old_archive)
    assert parsed_dates.call_count == 2
    assert len(found(old_archive.db, "資料")) == 2


def test_other_processes_can_write_while_a_rebuild_parses(old_archive):
    parse = EmailParser.parse_file
    writes = []

    def write_then_parse(**kwargs):
        if not writes:
            with closing(sqlite3.connect(old_archive.db.db_path, timeout=0)) as conn, conn:
                conn.execute("INSERT INTO sync_state VALUES ('other', 'process')")
            writes.append(1)
        return parse(**kwargs)

    with patch.object(EmailParser, "parse_file", write_then_parse):
        cmd_rebuild(old_archive)
    assert len(found(old_archive.db, "資料")) == 2


def test_missing_index_is_created_and_refilled(old_archive, capsys):
    with closing(sqlite3.connect(old_archive.db.db_path)) as conn, conn:
        conn.execute("DROP TABLE emails_fts")
    archive = EmailArchive(old_archive.archive_dir, {})
    cmd_verify(archive)
    assert "2 emails missing metadata (not indexed)" in capsys.readouterr().out
    cmd_rebuild(archive)
    assert len(found(archive.db, "資料")) == 2


def test_older_index_without_mail_is_renewed(tmp_path):
    db = ArchiveDatabase(tmp_path)
    with closing(sqlite3.connect(db.db_path)) as conn, conn:
        conn.execute("DELETE FROM sync_state")
        conn.execute("INSERT INTO emails_fts(rowid, body) VALUES (1, 'deleted')")
    db = ArchiveDatabase(tmp_path)
    add(db, "message")
    assert not db.has_outdated_index()
    assert found(db, "deleted") == set()


def test_rebuild_of_one_file_marks_it_indexed(old_archive, capsys):
    cmd_rebuild(old_archive)
    with closing(sqlite3.connect(old_archive.db.db_path)) as conn, conn:
        conn.execute("UPDATE emails SET indexed_hash = NULL WHERE subject = 'first'")
        filename = conn.execute("SELECT filename FROM emails WHERE subject = 'first'").fetchone()[0]
    cmd_rebuild(old_archive, file_path=old_archive.archive_dir / filename)
    capsys.readouterr()
    cmd_verify(old_archive)
    assert "All checks passed" in capsys.readouterr().out


def test_active_cache_renews_its_index(tmp_path):
    cache = ActiveCache(tmp_path)
    add(cache.db, "message")
    with closing(sqlite3.connect(cache.db.db_path)) as conn, conn:
        conn.execute("DELETE FROM sync_state")
    assert cache.db.has_outdated_index()
    cache.rebuild_index()
    add(cache.db, "message")
    assert not cache.db.has_outdated_index()


def test_search_page_and_json_report_an_older_index(old_archive):
    def outdated():
        page = create_test_app(old_archive).test_client().get("/search?q=first").get_data(as_text=True)
        status, document = search_document(lambda: (old_archive.archive_dir, {}), "first", 50, 0)
        assert status == 0
        return "ownmail rebuild" in page, json.loads(document)["index_outdated"]

    assert outdated() == (True, True)
    cmd_rebuild(old_archive)
    assert outdated() == (False, False)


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
