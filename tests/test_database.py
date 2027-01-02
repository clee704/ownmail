"""Tests for ArchiveDatabase class."""

import os
import re
import shlex
import sqlite3
import stat
import sys
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from lxml import html

sys.path.insert(0, str(Path(__file__).parent.parent))

from ownmail import ArchiveDatabase, roles
from ownmail.providers.live_gmail import KNOWN_SYSTEM_LABELS
from ownmail.query import parse_query


def _eid(provider_id, account=""):
    """Compute email_id from provider_id for tests."""
    return ArchiveDatabase.make_email_id(account, provider_id)


def _mode(path):
    return stat.S_IMODE(path.stat().st_mode)


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX file modes")
class TestDatabasePrivacy:
    """Only the owner can open the database and the directories ownmail creates for it."""

    @pytest.fixture(autouse=True)
    def umask(self):
        previous = os.umask(0o022)
        yield
        os.umask(previous)

    def test_new_database_and_directories_are_private(self, temp_dir):
        archive, index = temp_dir / "archive", temp_dir / "index"
        db = ArchiveDatabase(archive, db_dir=index)
        assert (_mode(archive), _mode(index)) == (0o700, 0o700)
        with closing(sqlite3.connect(db.db_path)) as conn, conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("INSERT INTO sync_state (key, value) VALUES ('k', 'v')")
            files = sorted(index.iterdir())
            assert [file.name for file in files] == ["ownmail.db", "ownmail.db-shm", "ownmail.db-wal"]
            assert [_mode(file) for file in files] == [0o600] * 3

    def test_existing_database_is_tightened_but_not_its_directory(self, temp_dir):
        temp_dir.chmod(0o755)
        target = temp_dir / "elsewhere.db"
        (temp_dir / "ownmail.db").symlink_to(target)
        with closing(sqlite3.connect(target)) as conn, conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("CREATE TABLE t (x)")
            conn.commit()
            files = [target, *temp_dir.glob("elsewhere.db-*")]
            assert len(files) == 3
            for file in files:
                file.chmod(0o644)
            ArchiveDatabase(temp_dir)
            assert [_mode(file) for file in files] == [0o600] * 3
        assert _mode(temp_dir) == 0o755

    def test_database_whose_mode_cannot_change_still_opens(self, temp_dir):
        path = ArchiveDatabase(temp_dir).db_path
        path.chmod(0o644)
        with patch.object(Path, "chmod", side_effect=PermissionError("not the owner")) as chmod:
            assert ArchiveDatabase(temp_dir).get_email_count() == 0
        chmod.assert_called()


class TestArchiveDatabaseInit:
    """Tests for database initialization."""

    def test_creates_database(self, temp_dir):
        """Test that database is created on initialization."""
        db = ArchiveDatabase(temp_dir)
        assert db.db_path.exists()
        assert db.db_path.name == "ownmail.db"

    def test_creates_tables(self, temp_dir):
        """Test that all required tables are created."""
        db = ArchiveDatabase(temp_dir)

        with sqlite3.connect(db.db_path) as conn:
            tables = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            table_names = [t[0] for t in tables]

        assert "emails" in table_names
        assert "sync_state" in table_names
        assert "emails_fts" in table_names

    def test_emails_table_schema(self, temp_dir):
        """Test that emails table has correct columns."""
        db = ArchiveDatabase(temp_dir)

        with sqlite3.connect(db.db_path) as conn:
            info = conn.execute("PRAGMA table_info(emails)").fetchall()
            columns = {row[1] for row in info}

        assert "email_id" in columns
        assert "provider_id" in columns
        assert "filename" in columns
        assert "downloaded_at" in columns
        assert "content_hash" in columns
        assert "indexed_hash" in columns


class TestArchiveDatabaseOperations:
    """Tests for database operations."""

    def test_mark_downloaded(self, temp_dir):
        """Test marking an email as downloaded."""
        db = ArchiveDatabase(temp_dir)

        db.mark_downloaded(_eid("msg123"), "msg123", "emails/2024/01/test.eml", "abc123hash")

        assert db.is_downloaded("msg123")
        assert not db.is_downloaded("nonexistent")

    def test_get_downloaded_ids(self, temp_dir):
        """Test getting all downloaded message IDs."""
        db = ArchiveDatabase(temp_dir)

        db.mark_downloaded(_eid("msg1"), "msg1", "file1.eml")
        db.mark_downloaded(_eid("msg2"), "msg2", "file2.eml")
        db.mark_downloaded(_eid("msg3"), "msg3", "file3.eml")

        ids = db.get_downloaded_ids()

        assert ids == {"msg1", "msg2", "msg3"}

    def test_get_tracked_filenames(self, temp_dir):
        """Test getting all tracked filenames."""
        db = ArchiveDatabase(temp_dir)

        db.mark_downloaded(_eid("msg1"), "msg1", "file1.eml", account="alice@example.com")
        db.mark_downloaded(_eid("msg2"), "msg2", "file2.eml", account="bob@example.com")

        assert db.get_tracked_filenames() == {"file1.eml", "file2.eml"}
        assert db.get_tracked_filenames(account="alice@example.com") == {"file1.eml"}
        assert db.get_tracked_filenames(account="nobody@example.com") == set()

    def test_history_id(self, temp_dir):
        """Test history ID get/set."""
        db = ArchiveDatabase(temp_dir)

        assert db.get_history_id() is None

        db.set_history_id("12345")
        assert db.get_history_id() == "12345"

        db.set_history_id("67890")
        assert db.get_history_id() == "67890"


class TestFullTextSearch:
    """Tests for FTS5 search functionality."""

    def test_index_email(self, temp_dir):
        """Test indexing an email."""
        db = ArchiveDatabase(temp_dir)
        db.mark_downloaded(_eid("msg1"), "msg1", "test.eml")

        db.index_email(
            email_id=_eid("msg1"),
            subject="Meeting Tomorrow",
            sender="boss@example.com",
            recipients="team@example.com",
            date_str="Mon, 1 Jan 2024 10:00:00",
            body="Please attend the meeting at 3pm.",
            attachments="agenda.pdf",
        )

        assert db.is_indexed(_eid("msg1"))

    def test_search_by_subject(self, temp_dir):
        """Test searching by subject."""
        db = ArchiveDatabase(temp_dir)
        db.mark_downloaded(_eid("msg1"), "msg1", "test.eml")

        db.index_email(
            email_id=_eid("msg1"),
            subject="Invoice from Amazon",
            sender="orders@amazon.com",
            recipients="me@example.com",
            date_str="Mon, 1 Jan 2024",
            body="Your order has shipped.",
            attachments="",
        )

        results = db.search("invoice")
        assert len(results) == 1
        assert results[0][0] == _eid("msg1")

    def test_search_by_sender(self, temp_dir):
        """Test searching by sender using from: prefix."""
        db = ArchiveDatabase(temp_dir)
        db.mark_downloaded(_eid("msg1"), "msg1", "test.eml")

        db.index_email(
            email_id=_eid("msg1"),
            subject="Hello",
            sender="john@example.com",
            recipients="me@example.com",
            date_str="Mon, 1 Jan 2024",
            body="How are you?",
            attachments="",
        )

        # The search converts from: to sender:
        results = db.search("from:john")
        assert len(results) == 1

    def test_search_no_results(self, temp_dir):
        """Test search with no matches."""
        db = ArchiveDatabase(temp_dir)

        results = db.search("nonexistent query xyz123")
        assert results == []

    def test_search_has_attachment(self, temp_dir):
        """Test has:attachment filter finds emails with attachments."""
        db = ArchiveDatabase(temp_dir)

        # Email with attachment
        db.mark_downloaded(_eid("msg1"), "msg1", "test1.eml")
        db.index_email(
            email_id=_eid("msg1"),
            subject="Report",
            sender="alice@example.com",
            recipients="bob@example.com",
            date_str="Mon, 1 Jan 2024",
            body="See attached",
            attachments="report.pdf",
        )

        # Email without attachment
        db.mark_downloaded(_eid("msg2"), "msg2", "test2.eml")
        db.index_email(
            email_id=_eid("msg2"),
            subject="Hi",
            sender="alice@example.com",
            recipients="bob@example.com",
            date_str="Mon, 1 Jan 2024",
            body="Just saying hi",
            attachments="",
        )

        results = db.search("has:attachment")
        assert len(results) == 1
        assert results[0][0] == _eid("msg1")

    @pytest.mark.parametrize("query", ["", "report"])
    def test_search_returns_attachment_flags(self, temp_dir, query):
        db = ArchiveDatabase(temp_dir)
        for provider_id, attachments in [("attached", "report.pdf"), ("plain", "")]:
            email_id = _eid(provider_id)
            db.mark_downloaded(email_id, provider_id, f"{provider_id}.eml")
            db.index_email(
                email_id,
                "Report",
                "sender@example.com",
                "reader@example.com",
                "Mon, 1 Jan 2024 10:00:00 +0000",
                "Report body",
                attachments,
                email_date="2024-01-01T10:00:00",
            )

        assert {row[0]: row[6] for row in db.search(query)} == {_eid("attached"): 1, _eid("plain"): 0}

    @pytest.mark.parametrize("query", ["report", "from:sender@example.com", 'subject:"unclosed'])
    def test_search_prints_nothing(self, temp_dir, capsys, query):
        """Search terms are private, and a server's output usually goes to a log file."""
        db = ArchiveDatabase(temp_dir)
        capsys.readouterr()
        db.search(query)
        assert capsys.readouterr() == ("", "")

    def test_search_attachment_type(self, temp_dir):
        """Test attachment:type filter finds emails with specific attachment types."""
        db = ArchiveDatabase(temp_dir)

        # Email with PDF
        db.mark_downloaded(_eid("msg1"), "msg1", "test1.eml")
        db.index_email(
            email_id=_eid("msg1"),
            subject="Report",
            sender="alice@example.com",
            recipients="bob@example.com",
            date_str="Mon, 1 Jan 2024",
            body="See attached PDF",
            attachments="report.pdf",
        )

        # Email with Excel
        db.mark_downloaded(_eid("msg2"), "msg2", "test2.eml")
        db.index_email(
            email_id=_eid("msg2"),
            subject="Spreadsheet",
            sender="alice@example.com",
            recipients="bob@example.com",
            date_str="Mon, 1 Jan 2024",
            body="See attached spreadsheet",
            attachments="data.xlsx",
        )

        results = db.search("attachment:pdf")
        assert len(results) == 1
        assert results[0][0] == _eid("msg1")

        results = db.search("attachment:xlsx")
        assert len(results) == 1
        assert results[0][0] == _eid("msg2")

    def test_clear_index(self, temp_dir):
        """Test clearing the search index."""
        db = ArchiveDatabase(temp_dir)
        db.mark_downloaded(_eid("msg1"), "msg1", "test.eml")

        db.index_email(
            email_id=_eid("msg1"),
            subject="Test",
            sender="test@test.com",
            recipients="",
            date_str="",
            body="Body",
            attachments="",
        )

        assert db.is_indexed(_eid("msg1"))

        db.clear_index()

        assert not db.is_indexed(_eid("msg1"))


class TestIndexLabels:
    def test_label_strings_are_preserved_exactly(self, temp_dir):
        db = ArchiveDatabase(temp_dir)
        email_id = _eid("msg1")
        db.mark_downloaded(email_id, "msg1", "test.eml")
        labels = ["Receipts, 2026", " Work ", "Work"]

        db.index_email(email_id, "Test", "from", "to", "date", "body", "", labels=labels)

        assert sorted(db.get_labels_for_email(email_id)) == sorted(labels)
        assert [row[0] for row in db.search('label:"Receipts, 2026"')] == [email_id]
        assert db.search("label:Receipts") == []
        assert db.search("label:2026") == []

    @pytest.mark.parametrize("labels", [None, []])
    def test_omitted_labels_preserve_and_empty_labels_clear(self, temp_dir, labels):
        db = ArchiveDatabase(temp_dir)
        email_id = _eid("msg1")
        db.mark_downloaded(email_id, "msg1", "test.eml")
        existing = ["Receipts, 2026", " Work "]
        db.index_email(email_id, "Old", "from", "to", "date", "body", "", labels=existing)

        db.index_email(email_id, "New", "from", "to", "date", "body", "", labels=labels)

        assert sorted(db.get_labels_for_email(email_id)) == (sorted(existing) if labels is None else [])

    def test_comma_separated_string_is_rejected_before_writes(self, temp_dir):
        db = ArchiveDatabase(temp_dir)
        email_id = _eid("msg1")
        db.mark_downloaded(email_id, "msg1", "test.eml")
        db.index_email(email_id, "Original", "from", "to", "date", "body", "", labels=["Work"])

        with sqlite3.connect(db.db_path) as conn:
            with pytest.raises(TypeError, match="labels must be a list"):
                db.index_email(email_id, "Changed", "from", "to", "date", "body", "", conn=conn, labels="a,b")
            assert conn.execute("SELECT subject FROM emails WHERE email_id = ?", (email_id,)).fetchone() == (
                "Original",
            )
        assert db.get_labels_for_email(email_id) == ["Work"]


class TestDatabaseStats:
    """Tests for database statistics."""

    def test_get_stats_empty(self, temp_dir):
        """Test stats on empty database."""
        db = ArchiveDatabase(temp_dir)
        stats = db.get_stats()

        assert stats["total_emails"] == 0
        assert stats["indexed_emails"] == 0

    def test_get_stats_with_data(self, temp_dir):
        """Test stats with some data."""
        db = ArchiveDatabase(temp_dir)

        db.mark_downloaded(_eid("msg1"), "msg1", "f1.eml")
        db.mark_downloaded(_eid("msg2"), "msg2", "f2.eml")
        db.index_email(_eid("msg1"), "Subj", "From", "To", "Date", "Body", "")

        # Also set indexed_hash for msg1 (simulates actual index flow)
        with sqlite3.connect(db.db_path) as conn:
            conn.execute(f"UPDATE emails SET indexed_hash = 'hash1' WHERE email_id = '{_eid('msg1')}'")

        stats = db.get_stats()

        assert stats["total_emails"] == 2
        assert stats["indexed_emails"] == 1

    def test_get_stats_per_account(self, temp_dir):
        """Test stats filtered by account."""
        db = ArchiveDatabase(temp_dir)

        db.mark_downloaded(_eid("msg1", "alice@gmail.com"), "msg1", "f1.eml", account="alice@gmail.com")
        db.mark_downloaded(_eid("msg2", "alice@gmail.com"), "msg2", "f2.eml", account="alice@gmail.com")
        db.mark_downloaded(_eid("msg3", "bob@gmail.com"), "msg3", "f3.eml", account="bob@gmail.com")

        stats_alice = db.get_stats(account="alice@gmail.com")
        stats_bob = db.get_stats(account="bob@gmail.com")

        assert stats_alice["total_emails"] == 2
        assert stats_bob["total_emails"] == 1


class TestPerAccountOperations:
    """Tests for per-account database operations."""

    def test_sync_state_per_account(self, temp_dir):
        """Test sync state is stored per account."""
        db = ArchiveDatabase(temp_dir)

        db.set_sync_state("alice@gmail.com", "history_id", "alice_history")
        db.set_sync_state("bob@gmail.com", "history_id", "bob_history")

        assert db.get_sync_state("alice@gmail.com", "history_id") == "alice_history"
        assert db.get_sync_state("bob@gmail.com", "history_id") == "bob_history"

    def test_a_new_message_never_matches_the_words_of_a_deleted_one(self, temp_dir):
        db = ArchiveDatabase(temp_dir / "test.db")
        ids = {"first": "a" * 24, "last": "b" * 24}
        for name, email_id in ids.items():
            db.mark_downloaded(email_id, name, f"{name}.eml")
            db.index_email(email_id, f"word{name}", "", "", "", "", "")
        db.trash_email(ids["last"], "trash/last.eml")
        db.permanently_delete_emails([ids["last"]])
        db.mark_downloaded("c" * 24, "new", "new.eml")
        db.index_email("c" * 24, "other", "", "", "", "", "")
        assert db.search("wordlast") == []
        assert len(db.search("other")) == 1

    def test_get_downloaded_ids_per_account(self, temp_dir):
        """Test getting downloaded IDs filtered by account."""
        db = ArchiveDatabase(temp_dir)

        db.mark_downloaded(_eid("msg1", "alice@gmail.com"), "msg1", "f1.eml", account="alice@gmail.com")
        db.mark_downloaded(_eid("msg2", "alice@gmail.com"), "msg2", "f2.eml", account="alice@gmail.com")
        db.mark_downloaded(_eid("msg3", "bob@gmail.com"), "msg3", "f3.eml", account="bob@gmail.com")

        alice_ids = db.get_downloaded_ids(account="alice@gmail.com")
        bob_ids = db.get_downloaded_ids(account="bob@gmail.com")
        all_ids = db.get_downloaded_ids()

        assert alice_ids == {"msg1", "msg2"}
        assert bob_ids == {"msg3"}
        assert all_ids == {"msg1", "msg2", "msg3"}

    def test_is_downloaded_per_account(self, temp_dir):
        """Test is_downloaded with account filter."""
        db = ArchiveDatabase(temp_dir)

        db.mark_downloaded(_eid("msg1", "alice@gmail.com"), "msg1", "f1.eml", account="alice@gmail.com")

        assert db.is_downloaded("msg1", account="alice@gmail.com") is True
        assert db.is_downloaded("msg1", account="bob@gmail.com") is False
        assert db.is_downloaded("msg1") is True

    def test_history_id_per_account(self, temp_dir):
        """Test history ID stored per account."""
        db = ArchiveDatabase(temp_dir)

        db.set_history_id("alice_history", account="alice@gmail.com")
        db.set_history_id("bob_history", account="bob@gmail.com")

        assert db.get_history_id(account="alice@gmail.com") == "alice_history"
        assert db.get_history_id(account="bob@gmail.com") == "bob_history"


HELP_PAGE = Path(__file__).parents[1] / "ownmail" / "templates" / "help.html"


def _help_examples():
    """Return the section and query of every example on the help page, without bare names such as cc:."""
    rows = html.fromstring(HELP_PAGE.read_text(encoding="utf-8")).xpath("//table//td[1]/code")
    examples = [(code.xpath("string(preceding::h3[1])"), code.text_content()) for code in rows]
    return [(section, query) for section, query in examples if not query.endswith(":")]


def _readme_queries():
    """Return the queries of the commands in the search section of README.md."""
    readme = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    section = readme.partition("\n## Search\n")[2].partition("\n### ")[0]
    queries = [shlex.split(line)[-1] for line in re.findall(r"^ownmail search .+", section, re.MULTILINE)]
    assert queries, "README.md has no search examples under ## Search"
    return queries


@pytest.fixture(scope="module")
def new_archive(tmp_path_factory):
    """An archive with only the labels that a new download saves."""
    db = ArchiveDatabase(tmp_path_factory.mktemp("new"))
    system = {
        label
        for label in KNOWN_SYSTEM_LABELS - roles.GMAIL_STATUS_LABELS
        if roles.role_for_gmail_label(label) not in roles.DEFAULT_EXCLUDE_ROLES
    }
    text = "apple orange invoice urgent report hello world wi-fi dinner movie"
    rows = [
        ("Alice <user@example.com>", "urgent meeting: hotel receipt", text, "report.pdf"),
        ("Boss <boss@work.com>", "Hotel reservation, E-Ticket", text, "setup.exe"),
        ("Amazon <spam@spam.com>", "Meeting", "invoice", ""),
        ("user@example.com", "Notes", "apple report wifi", ""),
    ]
    for index, (sender, subject, body, attachment) in enumerate(rows):
        date = "2024-01-20T12:00:00"
        db.mark_downloaded(_eid(str(index)), str(index), f"{index}.eml", email_date=date)
        labels = [*system, "[Gmail]/All Mail", "Work", "Travel", "Receipts", "Receipts, 2026"]
        db.index_email(_eid(str(index)), subject, sender, "user@example.com", date, body, attachment, labels=labels)
    return db


class TestSearchHelpExamples:
    """Run the documented queries against messages that distinguish their meanings."""

    # Mail that a download leaves on the server
    NOT_DOWNLOADED = {f"role:{role}" for role in roles.DEFAULT_EXCLUDE_ROLES} | {"is:active"}

    @pytest.mark.parametrize(
        "query",
        [query for section, query in _help_examples() if section != "Gmail operators"] + _readme_queries(),
    )
    def test_every_example_finds_new_mail(self, new_archive, query):
        assert parse_query(query).error is None
        if query not in self.NOT_DOWNLOADED:
            # An exclusion is a useful example only if it has something to exclude.
            found = query if " " in query else query.removeprefix("-")
            assert new_archive.search(found, tz=ZoneInfo("UTC"))

    @pytest.mark.parametrize("query", [query for section, query in _help_examples() if section == "Gmail operators"])
    def test_gmail_operators_are_errors(self, query):
        assert "ownmail does not support" in parse_query(query).error

    FRUIT = {"apple-only", "orange-only", "apple-orange", "apple-phrase", "apple-separated"}

    def _db(self, temp_dir):
        db = ArchiveDatabase(temp_dir)
        # name, subject, body, sender, attachment, labels, date
        rows = [
            ("apple-only", "apple", "", "", "", ["Work"], None),
            ("orange-only", "orange", "", "", "", ["Work"], None),
            ("apple-orange", "apple orange", "", "", "", ["Work", "Travel"], None),
            ("apple-phrase", "apple exact phrase", "", "", "", ["Travel"], None),
            ("apple-separated", "apple exact separate phrase", "", "", "", [], None),
            ("labels-only", "pear", "", "", "", ["Work", "Travel"], None),
            (
                "pdf-report",
                "urgent report",
                "meeting",
                "boss@work.com",
                "document.pdf",
                ["Work"],
                "2024-01-01T00:00:00+00:00",
            ),
            ("pdf-invoice", "invoice", "", "Amazon <orders@amazon.com>", "document.pdf", ["Work"], None),
            ("plain-invoice", "invoice", "", "", "", [], None),
            ("plain-report", "report", "", "Amazon <orders@amazon.com>", "", [], None),
            ("pdf-unrelated", "notice", "urgent", "boss@work.com", "document.pdf", [], None),
            ("urgent-old", "urgent", "", "", "", [], "2023-12-31T23:59:59+00:00"),
            ("urgent-later", "urgent", "", "", "", [], "2025-01-01T00:00:00+00:00"),
            ("spam-meeting", "meeting", "", "spam@spam.com", "", [], None),
        ]
        for name, subject, body, sender, attachments, labels, date in rows:
            date = date or "2024-02-01T12:00:00+00:00"
            db.mark_downloaded(_eid(name), name, f"{name}.eml", email_date=date)
            db.index_email(
                _eid(name),
                subject,
                sender or "sender@example.test",
                "reader@example.test",
                date,
                body,
                attachments,
                labels=labels,
            )
        return db

    @pytest.mark.parametrize(
        ("section", "row_number", "expected"),
        [
            ("Boolean operators", 1, {"apple-orange"}),
            ("Boolean operators", 2, FRUIT),
            ("Boolean operators", 3, {"apple-only", "orange-only", "apple-orange"}),
            ("Boolean operators", 4, {"apple-orange", "labels-only"}),
            ("Boolean operators", 5, {"apple-only", "apple-phrase", "apple-separated"}),
            ("Boolean operators", 6, {"apple-only", "apple-orange", "apple-separated"}),
            (
                "Boolean operators",
                7,
                {
                    "apple-only",
                    "apple-phrase",
                    "apple-separated",
                    "labels-only",
                    "pdf-report",
                    "pdf-invoice",
                    "plain-invoice",
                    "plain-report",
                    "pdf-unrelated",
                    "urgent-old",
                    "urgent-later",
                    "spam-meeting",
                },
            ),
            ("Phrases & grouping", 2, FRUIT),
            ("Phrases & grouping", 3, {"pdf-report", "pdf-unrelated"}),
            ("Phrases & grouping", 4, {"plain-report"}),
            ("Examples", 1, {"pdf-invoice"}),
            ("Examples", 2, {"pdf-report", "urgent-later"}),
            ("Examples", 3, {"pdf-report", "pdf-invoice"}),
            ("Examples", 4, {"pdf-report"}),
            ("Examples", 5, {"pdf-report"}),
        ],
    )
    def test_documented_query_results(self, temp_dir, section, row_number, expected):
        db = self._db(temp_dir)
        document = html.fromstring(HELP_PAGE.read_text(encoding="utf-8"))
        rows = document.xpath("//h3[normalize-space()=$section]/following-sibling::table[1]//tr", section=section)
        query = rows[row_number - 1].xpath("string(td[1]/code)")

        assert {row[0] for row in db.search(query, tz=ZoneInfo("UTC"))} == {_eid(name) for name in expected}, query


class TestSearchSorting:
    """Tests for search with different sort options."""

    def test_search_sort_date_desc(self, temp_dir):
        """Test search with date descending sort."""
        db = ArchiveDatabase(temp_dir)

        # email_date determines sort order
        db.mark_downloaded(
            _eid("msg1"), "msg1", "emails/2024/01/20240101_120000_abc.eml", email_date="2024-01-01T12:00:00"
        )
        db.mark_downloaded(
            _eid("msg2"), "msg2", "emails/2024/02/20240201_120000_def.eml", email_date="2024-02-01T12:00:00"
        )
        db.index_email(_eid("msg1"), "Test", "from", "to", "date", "body", "")
        db.index_email(_eid("msg2"), "Test", "from", "to", "date", "body", "")

        results = db.search("test", sort="date_desc")

        assert len(results) == 2
        # Newest first
        assert results[0][0] == _eid("msg2")
        assert results[1][0] == _eid("msg1")

    def test_search_sort_date_asc(self, temp_dir):
        """Test search with date ascending sort."""
        db = ArchiveDatabase(temp_dir)

        db.mark_downloaded(
            _eid("msg1"), "msg1", "emails/2024/01/20240101_120000_abc.eml", email_date="2024-01-01T12:00:00"
        )
        db.mark_downloaded(
            _eid("msg2"), "msg2", "emails/2024/02/20240201_120000_def.eml", email_date="2024-02-01T12:00:00"
        )
        db.index_email(_eid("msg1"), "Test", "from", "to", "date", "body", "")
        db.index_email(_eid("msg2"), "Test", "from", "to", "date", "body", "")

        results = db.search("test", sort="date_asc")

        assert len(results) == 2
        # Oldest first
        assert results[0][0] == _eid("msg1")
        assert results[1][0] == _eid("msg2")


class TestSearchDateFilters:
    """Tests for before: and after: date filters."""

    def test_search_after_filter(self, temp_dir):
        """Test search with after: date filter."""
        db = ArchiveDatabase(temp_dir)

        db.mark_downloaded(
            _eid("msg1"), "msg1", "emails/2024/01/20240115_120000_abc.eml", email_date="2024-01-15T12:00:00"
        )
        db.mark_downloaded(
            _eid("msg2"), "msg2", "emails/2024/02/20240215_120000_def.eml", email_date="2024-02-15T12:00:00"
        )
        db.index_email(_eid("msg1"), "Test", "from", "to", "date", "body", "")
        db.index_email(_eid("msg2"), "Test", "from", "to", "date", "body", "")

        results = db.search("test after:2024-02-01")

        # Only msg2 is after 2024-02-01
        assert len(results) == 1
        assert results[0][0] == _eid("msg2")

    def test_search_before_filter(self, temp_dir):
        """Test search with before: date filter."""
        db = ArchiveDatabase(temp_dir)

        db.mark_downloaded(
            _eid("msg1"), "msg1", "emails/2024/01/20240115_120000_abc.eml", email_date="2024-01-15T12:00:00"
        )
        db.mark_downloaded(
            _eid("msg2"), "msg2", "emails/2024/02/20240215_120000_def.eml", email_date="2024-02-15T12:00:00"
        )
        db.index_email(_eid("msg1"), "Test", "from", "to", "date", "body", "")
        db.index_email(_eid("msg2"), "Test", "from", "to", "date", "body", "")

        results = db.search("test before:2024-02-01")

        # Only msg1 is before 2024-02-01
        assert len(results) == 1
        assert results[0][0] == _eid("msg1")


class TestSearchLabelFilter:
    """Tests for label: filter using labels column."""

    def test_search_label_only(self, temp_dir):
        """Test search with label: only (no other terms)."""
        db = ArchiveDatabase(temp_dir)

        db.mark_downloaded(_eid("msg1"), "msg1", "emails/2024/01/20240115_120000_abc.eml")
        db.mark_downloaded(_eid("msg2"), "msg2", "emails/2024/02/20240215_120000_def.eml")
        db.index_email(_eid("msg1"), "Test1", "from", "to", "date", "body", "", labels=["INBOX", "IMPORTANT"])
        db.index_email(_eid("msg2"), "Test2", "from", "to", "date", "body", "", labels=["INBOX"])

        results = db.search("label:IMPORTANT")

        assert len(results) == 1
        assert results[0][0] == _eid("msg1")

    def test_search_label_with_text(self, temp_dir):
        """Test search with label: and text query."""
        db = ArchiveDatabase(temp_dir)

        db.mark_downloaded(_eid("msg1"), "msg1", "emails/2024/01/20240115_120000_abc.eml")
        db.mark_downloaded(_eid("msg2"), "msg2", "emails/2024/02/20240215_120000_def.eml")
        db.index_email(_eid("msg1"), "Invoice", "from", "to", "date", "body", "", labels=["IMPORTANT"])
        db.index_email(_eid("msg2"), "Invoice", "from", "to", "date", "body", "", labels=["INBOX"])

        results = db.search("invoice label:IMPORTANT")

        assert len(results) == 1
        assert results[0][0] == _eid("msg1")


class TestAccountManagement:
    """Tests for account management methods."""

    def test_get_accounts(self, temp_dir):
        """Test getting list of accounts."""
        db = ArchiveDatabase(temp_dir)

        db.mark_downloaded(_eid("msg1", "alice@gmail.com"), "msg1", "f1.eml", account="alice@gmail.com")
        db.mark_downloaded(_eid("msg2", "bob@gmail.com"), "msg2", "f2.eml", account="bob@gmail.com")
        db.mark_downloaded(_eid("msg3", "alice@gmail.com"), "msg3", "f3.eml", account="alice@gmail.com")

        accounts = db.get_accounts()

        assert set(accounts) == {"alice@gmail.com", "bob@gmail.com"}

    def test_get_email_count_by_account(self, temp_dir):
        """Test getting email count per account."""
        db = ArchiveDatabase(temp_dir)

        db.mark_downloaded(_eid("msg1", "alice@gmail.com"), "msg1", "f1.eml", account="alice@gmail.com")
        db.mark_downloaded(_eid("msg2", "alice@gmail.com"), "msg2", "f2.eml", account="alice@gmail.com")
        db.mark_downloaded(_eid("msg3", "bob@gmail.com"), "msg3", "f3.eml", account="bob@gmail.com")
        db.mark_downloaded(_eid("msg4"), "msg4", "f4.eml")  # Legacy, no account

        counts = db.get_email_count_by_account()

        assert counts.get("alice@gmail.com") == 2
        assert counts.get("bob@gmail.com") == 1
        assert counts.get("(legacy)") == 1  # Legacy entry


class TestSearchWithAccount:
    """Tests for search with account filtering."""

    def test_search_filters_by_account(self, temp_dir):
        """Test that search can filter by account."""
        db = ArchiveDatabase(temp_dir)

        db.mark_downloaded(_eid("msg1", "alice@gmail.com"), "msg1", "f1.eml", account="alice@gmail.com")
        db.mark_downloaded(_eid("msg2", "bob@gmail.com"), "msg2", "f2.eml", account="bob@gmail.com")

        db.index_email(_eid("msg1", "alice@gmail.com"), "Invoice Alice", "From", "To", "Date", "Body", "")
        db.index_email(_eid("msg2", "bob@gmail.com"), "Invoice Bob", "From", "To", "Date", "Body", "")

        results_alice = db.search("invoice", account="alice@gmail.com")
        results_bob = db.search("invoice", account="bob@gmail.com")
        results_all = db.search("invoice")

        assert len(results_alice) == 1
        assert results_alice[0][0] == _eid("msg1", "alice@gmail.com")
        assert len(results_bob) == 1
        assert results_bob[0][0] == _eid("msg2", "bob@gmail.com")
        assert len(results_all) == 2


class TestTrashOperations:
    """Tests for trash/restore/delete operations."""

    def test_trash_email(self, temp_dir):
        """Test trashing an email updates DB correctly."""
        db = ArchiveDatabase(temp_dir)
        eid = _eid("msg1")
        db.mark_downloaded(eid, "msg1", "sources/gmail/2024/01/test.eml")

        original = db.trash_email(eid, "trash/test.eml")
        assert original == "sources/gmail/2024/01/test.eml"

        info = db.get_email_by_id(eid)
        assert info[1] == "trash/test.eml"  # filename updated
        assert info[5] is not None  # trashed_at set

    def test_trash_email_not_found(self, temp_dir):
        """Test trashing a non-existent email returns None."""
        db = ArchiveDatabase(temp_dir)
        assert db.trash_email("nonexistent", "trash/x.eml") is None

    def test_trash_already_trashed(self, temp_dir):
        """Test trashing an already-trashed email returns None."""
        db = ArchiveDatabase(temp_dir)
        eid = _eid("msg1")
        db.mark_downloaded(eid, "msg1", "sources/gmail/2024/01/test.eml")
        db.trash_email(eid, "trash/test.eml")
        assert db.trash_email(eid, "trash/test2.eml") is None

    def test_restore_email(self, temp_dir):
        """Test restoring an email from trash."""
        db = ArchiveDatabase(temp_dir)
        eid = _eid("msg1")
        db.mark_downloaded(eid, "msg1", "sources/gmail/2024/01/test.eml")
        db.trash_email(eid, "trash/test.eml")

        result = db.restore_email(eid)
        assert result == ("trash/test.eml", "sources/gmail/2024/01/test.eml")

        info = db.get_email_by_id(eid)
        assert info[1] == "sources/gmail/2024/01/test.eml"
        assert info[5] is None  # trashed_at cleared

    def test_restore_not_trashed(self, temp_dir):
        """Test restoring a non-trashed email returns None."""
        db = ArchiveDatabase(temp_dir)
        eid = _eid("msg1")
        db.mark_downloaded(eid, "msg1", "test.eml")
        assert db.restore_email(eid) is None

    def test_permanently_delete(self, temp_dir):
        """Test permanently deleting emails."""
        db = ArchiveDatabase(temp_dir)
        eid1 = _eid("msg1")
        eid2 = _eid("msg2")
        db.mark_downloaded(eid1, "msg1", "f1.eml")
        db.mark_downloaded(eid2, "msg2", "f2.eml")
        db.trash_email(eid1, "trash/f1.eml")
        db.trash_email(eid2, "trash/f2.eml")

        count = db.permanently_delete_emails([eid1, eid2])
        assert count == 2
        assert db.get_email_by_id(eid1) is None
        assert db.get_email_by_id(eid2) is None

    def test_permanently_delete_empty(self, temp_dir):
        """Test permanently deleting empty list."""
        db = ArchiveDatabase(temp_dir)
        assert db.permanently_delete_emails([]) == 0

    @pytest.mark.parametrize("attachments", ["", "report.pdf"])
    def test_get_trashed_emails(self, temp_dir, attachments):
        """Test listing trashed emails."""
        db = ArchiveDatabase(temp_dir)
        eid = _eid("msg1")
        db.mark_downloaded(eid, "msg1", "test.eml")
        db.index_email(eid, "Report", "sender", "reader", "2024-01-01", "Report body", attachments)
        db.trash_email(eid, "trash/test.eml")

        rows = db.get_trashed_emails()
        assert len(rows) == 1
        assert rows[0][0] == eid
        assert rows[0][8] == bool(attachments)

    def test_get_trash_count(self, temp_dir):
        """Test counting trashed emails."""
        db = ArchiveDatabase(temp_dir)
        assert db.get_trash_count() == 0

        eid = _eid("msg1")
        db.mark_downloaded(eid, "msg1", "test.eml")
        db.trash_email(eid, "trash/test.eml")
        assert db.get_trash_count() == 1

    def test_search_excludes_trashed(self, temp_dir):
        """Test that search excludes trashed emails."""
        db = ArchiveDatabase(temp_dir)
        eid1 = _eid("msg1")
        eid2 = _eid("msg2")
        db.mark_downloaded(eid1, "msg1", "f1.eml")
        db.mark_downloaded(eid2, "msg2", "f2.eml")
        db.index_email(eid1, "Hello World", "sender", "rcpt", "2024-01-01", "body", "")
        db.index_email(eid2, "Hello Again", "sender", "rcpt", "2024-01-02", "body", "")

        # Both should appear before trash
        results = db.search("Hello")
        assert len(results) == 2

        # Trash one
        db.trash_email(eid1, "trash/f1.eml")

        # Only one should appear
        results = db.search("Hello")
        assert len(results) == 1
        assert results[0][0] == eid2

    def test_get_stats_excludes_trashed(self, temp_dir):
        """Test that stats exclude trashed emails."""
        db = ArchiveDatabase(temp_dir)
        eid1 = _eid("msg1")
        eid2 = _eid("msg2")
        db.mark_downloaded(eid1, "msg1", "f1.eml")
        db.mark_downloaded(eid2, "msg2", "f2.eml")

        stats = db.get_stats()
        assert stats["total_emails"] == 2
        assert stats["trash_count"] == 0

        db.trash_email(eid1, "trash/f1.eml")
        stats = db.get_stats()
        assert stats["total_emails"] == 1
        assert stats["trash_count"] == 1

    def test_schema_has_trash_columns(self, temp_dir):
        """Test that trash columns exist in schema."""
        db = ArchiveDatabase(temp_dir)
        with sqlite3.connect(db.db_path) as conn:
            info = conn.execute("PRAGMA table_info(emails)").fetchall()
            columns = {row[1] for row in info}
        assert "trashed_at" in columns
        assert "original_filename" in columns


LEGACY_SCHEMA = """
    CREATE TABLE emails (
        message_id TEXT PRIMARY KEY,
        filename TEXT,
        downloaded_at TEXT,
        content_hash TEXT,
        indexed_hash TEXT,
        account TEXT,
        labels TEXT,
        email_date TEXT,
        subject TEXT,
        sender TEXT,
        recipients TEXT,
        date_str TEXT,
        snippet TEXT,
        sender_email TEXT,
        recipient_emails TEXT,
        has_attachments INTEGER DEFAULT 0
    )
"""


class TestMessageIdMigration:
    """Tests for the message_id -> email_id schema migration."""

    def _legacy_db(self, temp_dir, rows=()):
        """Write a pre-migration database file and return its path."""
        db_path = temp_dir / "ownmail.db"
        with sqlite3.connect(db_path) as conn:
            conn.execute(LEGACY_SCHEMA)
            for rowid, message_id, account in rows:
                conn.execute(
                    "INSERT INTO emails (rowid, message_id, filename, account, subject) VALUES (?, ?, ?, ?, ?)",
                    (rowid, message_id, f"{message_id}.eml", account, f"Subject {message_id}"),
                )
            conn.commit()
        return db_path

    def _columns(self, db_path):
        with sqlite3.connect(db_path) as conn:
            return {row[1] for row in conn.execute("PRAGMA table_info(emails)")}

    def test_migrates_legacy_schema(self, temp_dir, capsys):
        """A legacy database should gain email_id/provider_id columns."""
        db_path = self._legacy_db(temp_dir, [(1, "msg1", "a@example.com")])

        ArchiveDatabase(temp_dir)

        cols = self._columns(db_path)
        assert "email_id" in cols
        assert "provider_id" in cols
        assert "message_id" not in cols
        assert "migrated 1 rows" in capsys.readouterr().out

    def test_email_id_derived_from_account_and_message_id(self, temp_dir):
        """Each migrated row's email_id should match make_email_id."""
        db_path = self._legacy_db(temp_dir, [(1, "msg1", "a@example.com")])

        ArchiveDatabase(temp_dir)

        with sqlite3.connect(db_path) as conn:
            email_id, provider_id = conn.execute("SELECT email_id, provider_id FROM emails").fetchone()
        assert email_id == ArchiveDatabase.make_email_id("a@example.com", "msg1")
        assert provider_id == "msg1"

    def test_null_account_migrates_as_empty_string(self, temp_dir):
        """A row with no account should hash against an empty account."""
        db_path = self._legacy_db(temp_dir, [(1, "msg1", None)])

        ArchiveDatabase(temp_dir)

        with sqlite3.connect(db_path) as conn:
            (email_id,) = conn.execute("SELECT email_id FROM emails").fetchone()
        assert email_id == ArchiveDatabase.make_email_id("", "msg1")

    def test_rowids_are_preserved(self, temp_dir):
        """rowids must survive so FTS5 and junction tables stay valid."""
        db_path = self._legacy_db(temp_dir, [(5, "msg5", "a@example.com"), (9, "msg9", "a@example.com")])

        ArchiveDatabase(temp_dir)

        with sqlite3.connect(db_path) as conn:
            rows = dict(conn.execute("SELECT rowid, provider_id FROM emails").fetchall())
        assert rows == {5: "msg5", 9: "msg9"}

    def test_other_columns_survive(self, temp_dir):
        """Non-key columns should carry across the migration."""
        db_path = self._legacy_db(temp_dir, [(1, "msg1", "a@example.com")])

        ArchiveDatabase(temp_dir)

        with sqlite3.connect(db_path) as conn:
            filename, subject = conn.execute("SELECT filename, subject FROM emails").fetchone()
        assert filename == "msg1.eml"
        assert subject == "Subject msg1"

    def test_empty_legacy_table_migrates(self, temp_dir, capsys):
        """A legacy database with no rows should still be migrated."""
        db_path = self._legacy_db(temp_dir)

        ArchiveDatabase(temp_dir)

        assert "email_id" in self._columns(db_path)
        assert "migrated 0 rows" in capsys.readouterr().out

    def test_fresh_database_is_not_migrated(self, temp_dir, capsys):
        """A brand new database should skip the migration entirely."""
        ArchiveDatabase(temp_dir)
        assert "Migrating database schema" not in capsys.readouterr().out

    def test_already_migrated_database_is_untouched(self, temp_dir, capsys):
        """Reopening a migrated database must not re-run the migration."""
        self._legacy_db(temp_dir, [(1, "msg1", "a@example.com")])
        ArchiveDatabase(temp_dir)
        capsys.readouterr()

        ArchiveDatabase(temp_dir)

        assert "Migrating database schema" not in capsys.readouterr().out

    def test_unexpected_schema_is_left_alone(self, temp_dir, capsys):
        """A table with neither key column should be skipped, not rewritten.

        Driven through the migration directly: such a table cannot support
        the rest of _init_db, so the guard is what matters here.
        """
        db = ArchiveDatabase(temp_dir)
        foreign = temp_dir / "foreign.db"
        with sqlite3.connect(foreign) as conn:
            conn.execute("CREATE TABLE emails (something_else TEXT)")
            conn.commit()
            capsys.readouterr()

            db._migrate_message_id_to_email_id(conn)

            assert "Migrating database schema" not in capsys.readouterr().out
            cols = {row[1] for row in conn.execute("PRAGMA table_info(emails)")}
        assert cols == {"something_else"}


class TestSearchNegatedFilters:
    """Tests for negated label and recipient filters in search."""

    def _db_with_email(self, temp_dir, *, labels=(), recipients=()):
        db = ArchiveDatabase(temp_dir)
        email_id = _eid("msg1")
        db.mark_downloaded(email_id, "msg1", "msg1.eml", email_date="2024-01-15T00:00:00+00:00")
        db.index_email(
            email_id=email_id,
            subject="Quarterly invoice",
            sender="billing@example.com",
            recipients=", ".join(recipients) or "user@example.com",
            date_str="2024-01-15",
            body="invoice body",
            attachments="",
        )
        if labels:
            with sqlite3.connect(db.db_path) as conn:
                (rowid,) = conn.execute("SELECT rowid FROM emails WHERE email_id = ?", (email_id,)).fetchone()
                for label in labels:
                    conn.execute(
                        "INSERT INTO email_labels (email_rowid, label, email_date) VALUES (?, ?, ?)",
                        (rowid, label, "2024-01-15T00:00:00+00:00"),
                    )
                conn.commit()
        return db

    def test_negated_label_excludes_match(self, temp_dir):
        """-label: should drop emails carrying that label."""
        db = self._db_with_email(temp_dir, labels=["Work"])
        assert db.search("invoice") != []
        assert db.search("invoice -label:Work") == []

    def test_negated_label_keeps_non_match(self, temp_dir):
        """-label: should keep emails without that label."""
        db = self._db_with_email(temp_dir, labels=["Work"])
        assert db.search("invoice -label:Personal") != []

    def test_negated_recipient_excludes_match(self, temp_dir):
        """-to: with an address should drop emails sent to it."""
        db = self._db_with_email(temp_dir, recipients=["bob@example.com"])
        assert db.search("invoice") != []
        assert db.search("invoice -to:bob@example.com") == []

    def test_negated_recipient_keeps_non_match(self, temp_dir):
        """-to: should keep emails sent to a different address."""
        db = self._db_with_email(temp_dir, recipients=["bob@example.com"])
        assert db.search("invoice -to:carol@example.com") != []

    def test_parse_error_returns_no_results(self, temp_dir):
        """A malformed query should return nothing; callers report the error."""
        db = self._db_with_email(temp_dir)
        assert db.search('invoice "unclosed') == []


class TestSearchLabelSorting:
    """Tests for label-filtered search ordering and FTS error handling."""

    def _db(self, temp_dir, rows):
        """Build a database with (provider_id, subject, date, labels) rows."""
        db = ArchiveDatabase(temp_dir)
        for provider_id, subject, date, labels in rows:
            email_id = _eid(provider_id)
            db.mark_downloaded(email_id, provider_id, f"{provider_id}.eml", email_date=date)
            db.index_email(
                email_id=email_id,
                subject=subject,
                sender="billing@example.com",
                recipients="user@example.com",
                date_str=date,
                body="invoice body",
                attachments="",
            )
            with sqlite3.connect(db.db_path) as conn:
                (rowid,) = conn.execute("SELECT rowid FROM emails WHERE email_id = ?", (email_id,)).fetchone()
                for label in labels:
                    conn.execute(
                        "INSERT INTO email_labels (email_rowid, label, email_date) VALUES (?, ?, ?)",
                        (rowid, label, date),
                    )
                conn.commit()
        return db

    ROWS = [
        ("m1", "Older invoice", "2024-01-01T00:00:00+00:00", ["Work"]),
        ("m2", "Newer invoice", "2024-06-01T00:00:00+00:00", ["Work"]),
    ]

    def test_label_filter_with_date_desc(self, temp_dir):
        """A label filter sorted date_desc should list newest first."""
        db = self._db(temp_dir, self.ROWS)
        results = db.search("label:Work", sort="date_desc")
        assert [r[2] for r in results] == ["Newer invoice", "Older invoice"]

    def test_label_filter_with_date_asc(self, temp_dir):
        """A label filter sorted date_asc should list oldest first."""
        db = self._db(temp_dir, self.ROWS)
        results = db.search("label:Work", sort="date_asc")
        assert [r[2] for r in results] == ["Older invoice", "Newer invoice"]

    def test_label_filter_with_fts_terms(self, temp_dir):
        """Combining a label with search terms should use the FTS path."""
        db = self._db(temp_dir, self.ROWS)
        assert len(db.search("invoice label:Work")) == 2
        assert db.search("invoice label:Personal") == []

    def test_recipient_filter_joins(self, temp_dir):
        """A to: filter with an address should match via the join table."""
        db = self._db(temp_dir, self.ROWS)
        assert len(db.search("to:user@example.com")) == 2
        assert db.search("to:nobody@example.com") == []

    def test_fts_syntax_error_returns_empty(self, temp_dir, capsys):
        """A malformed FTS query should return nothing rather than raise."""
        db = self._db(temp_dir, self.ROWS)
        assert db.search('subject:"unbalanced') == []

    def test_offset_paging(self, temp_dir):
        """Offset should skip earlier rows in the sorted result."""
        db = self._db(temp_dir, self.ROWS)
        page1 = db.search("label:Work", sort="date_desc", limit=1)
        page2 = db.search("label:Work", sort="date_desc", limit=1, offset=1)
        assert page1[0][2] == "Newer invoice"
        assert page2[0][2] == "Older invoice"


class TestSearchFilterCombinations:
    """Label and recipient filters combined with other bound filters (TASK-22)."""

    # Each decoy differs from "match" in exactly one filtered attribute.
    ROWS = [
        # (name, account, label, recipient, date)
        ("match", "a@example.com", "INBOX", "me@example.com", "2024-03-01T10:00:00+00:00"),
        ("labelled", "a@example.com", "Work", "me@example.com", "2024-03-01T10:00:00+00:00"),
        ("addressed", "a@example.com", "INBOX", "you@example.com", "2024-03-01T10:00:00+00:00"),
        ("later", "a@example.com", "INBOX", "me@example.com", "2024-09-01T10:00:00+00:00"),
        ("elsewhere", "b@example.com", "INBOX", "me@example.com", "2024-03-01T10:00:00+00:00"),
    ]

    def _db(self, temp_dir):
        db = ArchiveDatabase(temp_dir)
        for name, account, label, recipient, date in self.ROWS:
            email_id = _eid(name, account)
            db.mark_downloaded(email_id, name, f"{name}.eml", email_date=date, account=account)
            db.index_email(
                email_id=email_id,
                subject=f"Quarterly {name}",
                sender="boss@example.com",
                recipients=recipient,
                date_str=date,
                body="report body",
                attachments="",
                labels=[label],
            )
        return db

    @pytest.mark.parametrize(
        ("query", "account", "expected"),
        [
            ("quarterly label:INBOX before:2024-06-01", None, {"match", "addressed", "elsewhere"}),
            ("quarterly to:me@example.com before:2024-06-01", None, {"match", "labelled", "elsewhere"}),
            ("quarterly label:INBOX", "a@example.com", {"match", "addressed", "later"}),
            ("to:me@example.com label:INBOX", None, {"match", "later", "elsewhere"}),
            ("label:INBOX to:me@example.com", None, {"match", "later", "elsewhere"}),
            ("quarterly to:me@example.com label:INBOX after:2024-06-01", "a@example.com", {"later"}),
            ("to:me@example.com label:INBOX before:2024-06-01", "a@example.com", {"match"}),
        ],
    )
    def test_each_filter_binds_its_own_value(self, temp_dir, query, account, expected):
        db = self._db(temp_dir)
        results = db.search(query, account=account)
        assert {row[2].removeprefix("Quarterly ") for row in results} == expected


class TestRepeatedFilters:
    """Repeated label and recipient filters all apply (TASK-21)."""

    ROWS = [
        # (name, labels, recipients)
        ("a", ["A"], "a@example.com"),
        ("b", ["B"], "b@example.com"),
        ("ab", ["A", "B"], "a@example.com, b@example.com"),
        ("neither", ["C"], "c@example.com"),
    ]

    def _db(self, temp_dir):
        db = ArchiveDatabase(temp_dir)
        for name, labels, recipients in self.ROWS:
            email_id = _eid(name)
            db.mark_downloaded(email_id, name, f"{name}.eml", email_date="2024-03-01T10:00:00+00:00")
            db.index_email(
                email_id=email_id,
                subject=f"Report {name}",
                sender="boss@example.com",
                recipients=recipients,
                date_str="2024-03-01",
                body="report body",
                attachments="",
                labels=labels,
            )
        return db

    @pytest.mark.parametrize(
        ("query", "expected"),
        [
            ("label:A label:B", {"ab"}),
            ("report label:A label:B", {"ab"}),
            ("-label:A -label:B", {"neither"}),
            ("label:A -label:B", {"a"}),
            ("to:a@example.com to:b@example.com", {"ab"}),
            ("-to:a@example.com -to:b@example.com", {"neither"}),
            ("report to:a@example.com -to:b@example.com label:A", {"a"}),
        ],
    )
    def test_every_term_applies(self, temp_dir, query, expected):
        db = self._db(temp_dir)
        assert {row[2].removeprefix("Report ") for row in db.search(query)} == expected


class TestRoleFilter:
    """Tests for the role: filter, which unions every spelling of a role."""

    DATE = "2024-03-01T10:00:00+00:00"

    def _db(self, temp_dir, rows):
        """Build a database from (provider_id, subject, labels) rows."""
        db = ArchiveDatabase(temp_dir)
        for provider_id, subject, labels in rows:
            email_id = _eid(provider_id)
            db.mark_downloaded(email_id, provider_id, f"{provider_id}.eml", email_date=self.DATE)
            db.index_email(
                email_id=email_id,
                subject=subject,
                sender="alice@example.com",
                recipients="user@example.com",
                date_str=self.DATE,
                body="message body",
                attachments="",
                labels=labels,
            )
        return db

    # Two providers spelling 'sent' differently, and one message carrying both.
    ROWS = [
        ("m1", "From the API", ["SENT"]),
        ("m2", "From IMAP", ["[Gmail]/Sent Mail"]),
        ("m3", "Both spellings", ["SENT", "[Gmail]/Sent Mail"]),
        ("m4", "Inbox only", ["INBOX"]),
        ("m5", "Dovecot trash", ["INBOX.Trash"]),
        ("m6", "User label", ["Receipts"]),
    ]

    def _subjects(self, db, query, **kwargs):
        return sorted(row[2] for row in db.search(query, **kwargs))

    def test_role_unions_provider_spellings(self, temp_dir):
        """role:sent finds mail from both providers; label: only finds one spelling."""
        db = self._db(temp_dir, self.ROWS)
        assert self._subjects(db, "role:sent") == ["Both spellings", "From IMAP", "From the API"]
        assert self._subjects(db, "label:SENT") == ["Both spellings", "From the API"]

    def test_message_with_two_matching_labels_appears_once(self, temp_dir):
        """EXISTS, not a JOIN — otherwise m3 would come back twice."""
        db = self._db(temp_dir, self.ROWS)
        assert [row[2] for row in db.search("role:sent")].count("Both spellings") == 1

    def test_role_resolves_names_no_provider_shares(self, temp_dir):
        """A Dovecot-style INBOX.Trash resolves through the leaf-name table."""
        db = self._db(temp_dir, self.ROWS)
        assert self._subjects(db, "role:trash") == ["Dovecot trash"]

    def test_role_with_no_labels_in_archive_matches_nothing(self, temp_dir):
        """Nothing resolves to drafts here, so the result is empty, not everything."""
        db = self._db(temp_dir, self.ROWS)
        assert db.search("role:drafts") == []

    def test_role_combines_with_fts_terms(self, temp_dir):
        """The role clause has to survive the FTS code path too."""
        db = self._db(temp_dir, self.ROWS)
        assert self._subjects(db, "body role:sent") == ["Both spellings", "From IMAP", "From the API"]
        assert db.search("body role:drafts") == []

    def test_negated_role_excludes_every_spelling(self, temp_dir):
        """-role:sent must drop the IMAP spelling as well as the API one."""
        db = self._db(temp_dir, self.ROWS)
        assert self._subjects(db, "-role:sent") == ["Dovecot trash", "Inbox only", "User label"]

    def test_negated_role_with_no_labels_excludes_nothing(self, temp_dir):
        """Excluding a role the archive doesn't have must not filter everything out."""
        db = self._db(temp_dir, self.ROWS)
        assert len(db.search("-role:drafts")) == len(self.ROWS)

    def test_two_roles_mean_carries_both(self, temp_dir):
        """Neither term may be dropped: nothing here is both sent and inbox."""
        db = self._db(temp_dir, self.ROWS)
        assert db.search("role:sent role:inbox") == []
        db2 = self._db(temp_dir / "two", [("m7", "Sent and inboxed", ["SENT", "INBOX"])])
        assert self._subjects(db2, "role:sent role:inbox") == ["Sent and inboxed"]

    def test_unknown_role_matches_nothing(self, temp_dir):
        """The parser rejects it; search must not fall through to matching all."""
        db = self._db(temp_dir, self.ROWS)
        assert db.search("role:starred") == []


class TestGmailUserLabelsNamedLikeFolders:
    """TASK-26: on Gmail a label named 'Junk' is the owner's, not a role."""

    DATE = "2024-03-01T10:00:00+00:00"
    GMAIL = "g@example.com"
    IMAP = "i@example.com"

    def _db(self, temp_dir, rows, gmail_accounts=frozenset({GMAIL})):
        """Build a database from (provider_id, account, labels) rows."""
        db = ArchiveDatabase(temp_dir, gmail_accounts=gmail_accounts)
        for provider_id, account, labels in rows:
            email_id = _eid(provider_id, account)
            db.mark_downloaded(email_id, provider_id, f"{provider_id}.eml", account=account, email_date=self.DATE)
            db.index_email(
                email_id=email_id,
                subject=provider_id,
                sender="alice@example.com",
                recipients="user@example.com",
                date_str=self.DATE,
                body="body",
                attachments="",
                labels=labels,
            )
        return db

    ROWS = [
        ("gmail-label", GMAIL, ["Junk"]),
        ("gmail-trash", GMAIL, ["[Gmail]/Trash"]),
        ("imap-folder", IMAP, ["Junk"]),
        ("imported", None, ["Junk"]),
    ]

    def _subjects(self, db, query):
        return sorted(row[2] for row in db.search(query))

    def test_role_search_skips_the_gmail_user_label(self, temp_dir):
        db = self._db(temp_dir, self.ROWS)
        assert self._subjects(db, "role:spam") == ["imap-folder", "imported"]
        assert self._subjects(db, "-role:spam") == ["gmail-label", "gmail-trash"]

    def test_gmail_system_labels_still_resolve(self, temp_dir):
        db = self._db(temp_dir, self.ROWS)
        assert self._subjects(db, "role:trash") == ["gmail-trash"]

    def test_role_counts_skip_the_gmail_user_label(self, temp_dir):
        db = self._db(temp_dir, self.ROWS)
        assert db.get_role_counts() == {"spam": 2, "trash": 1}

    def test_a_label_gmail_holds_is_not_system_only(self, temp_dir):
        db = self._db(temp_dir, self.ROWS)
        assert db.get_system_labels() == {"[Gmail]/Trash"}

        imap_only = self._db(temp_dir / "imap", [("imap-folder", self.IMAP, ["Junk"])])
        assert imap_only.get_system_labels() == {"Junk"}

    def test_trashed_gmail_mail_does_not_make_a_user_label(self, temp_dir):
        """The sidebar counts searchable mail only, so this check must too."""
        db = self._db(temp_dir, self.ROWS)
        db.trash_email(_eid("gmail-label", self.GMAIL), "trash/gmail-label.eml")
        assert "Junk" in db.get_system_labels()

    def test_archive_is_one_label_across_accounts(self, temp_dir):
        """TASK-114: no role entry competes with the label of the same name."""
        db = self._db(temp_dir, [("gmail-label", self.GMAIL, ["Archive"]), ("imap-folder", self.IMAP, ["Archive"])])
        assert db.get_system_labels() == set()
        assert db.get_role_counts() == {}
        assert db.get_label_counts() == {"Archive": 2}

    def test_without_gmail_accounts_names_resolve_as_before(self, temp_dir):
        db = self._db(temp_dir, self.ROWS, gmail_accounts=frozenset())
        assert self._subjects(db, "role:spam") == ["gmail-label", "imap-folder", "imported"]
        assert db.get_system_labels() == {"Junk", "[Gmail]/Trash"}


class TestUndatedSearch:
    """Emails without a parsed date are found, after the dated ones."""

    UNDATED = {"u1", "u2", "u3"}

    @pytest.fixture
    def db(self, temp_dir):
        db = ArchiveDatabase(temp_dir)
        # Interleaved, so neither row order nor ID order gives the expected order.
        for name, date in [("u1", None), ("d2", "2024-02-01"), ("u2", None), ("d1", "2024-01-01"), ("u3", None)]:
            db.mark_downloaded(_eid(name), name, f"{name}.eml", email_date=date and f"{date}T10:00:00+00:00")
            db.index_email(_eid(name), name, "a@example.com", "b@example.com", "", "invoice", "", labels=["Work"])
        return db

    @staticmethod
    def _subjects(rows):
        return [row[2] for row in rows]

    @pytest.mark.parametrize("query", ["", "invoice", "-receipt", "label:Work", "from:a@example.com"])
    @pytest.mark.parametrize("sort, dated", [("date_desc", ["d2", "d1"]), ("date_asc", ["d1", "d2"])])
    @pytest.mark.parametrize("with_order", [False, True])
    def test_undated_follow_dated_in_both_orders_and_pages_are_complete(self, db, query, sort, dated, with_order):
        options = {"sort": sort, "_with_order": with_order}
        subjects = self._subjects(db.search(query, **options))
        assert subjects[:2] == dated
        assert set(subjects[2:]) == self.UNDATED and len(subjects) == 5
        pages = [db.search(query, limit=1, offset=offset, **options) for offset in range(6)]
        assert self._subjects(row for page in pages for row in page) == subjects

    @pytest.mark.parametrize(
        "query, expected",
        [
            ("before:2024-01-15", {"d1"}),
            ("-after:2024-01-15", {"d1"}),
            ("after:2024-01-15", {"d2"}),
            ("-before:2024-01-15", {"d2"}),
            ("(invoice OR receipt) -after:2024-01-15", {"d1"}),
        ],
    )
    def test_a_date_filter_leaves_undated_out(self, db, query, expected):
        assert set(self._subjects(db.search(query))) == expected

    def test_role_counts_and_system_labels_include_undated(self, temp_dir):
        db = ArchiveDatabase(temp_dir, gmail_accounts=frozenset({"g@example.com"}))
        for name, account, label in [("g", "g@example.com", "Junk"), ("i", "i@example.com", "Junk")]:
            db.mark_downloaded(_eid(name, account), name, f"{name}.eml", account=account)
            db.index_email(_eid(name, account), name, "", "", "", "", "", labels=[label])
        assert db.get_role_counts() == {"spam": 1}
        assert db.get_system_labels() == set()  # The Gmail owner's undated mail makes Junk a user label


class TestLabelCounts:
    """Tests for get_label_counts, which must agree with what search returns."""

    def _db(self, temp_dir):
        db = ArchiveDatabase(temp_dir)
        rows = [
            ("m1", "Kept", "2024-03-01T10:00:00+00:00", ["Work", "INBOX"]),
            ("m2", "Also kept", "2024-04-01T10:00:00+00:00", ["Work"]),
            ("m3", "Trashed later", "2024-05-01T10:00:00+00:00", ["Work", "Receipts"]),
            ("m4", "No parsed date", None, ["Work", "Undated"]),
        ]
        for provider_id, subject, date, labels in rows:
            email_id = _eid(provider_id)
            db.mark_downloaded(email_id, provider_id, f"{provider_id}.eml", email_date=date)
            db.index_email(
                email_id=email_id,
                subject=subject,
                sender="alice@example.com",
                recipients="user@example.com",
                date_str=date or "",
                body="body",
                attachments="",
                labels=labels,
            )
        db.trash_email(_eid("m3"), "trash/m3.eml")
        return db

    def test_counts_match_what_clicking_the_label_returns(self, temp_dir):
        """The count is a promise about result rows, so undated mail counts and trash does not."""
        db = self._db(temp_dir)
        counts = db.get_label_counts()
        assert counts["Work"] == 3  # m1, m2 and undated m4; m3 is trashed
        assert len(db.search("label:Work")) == counts["Work"]

    def test_label_only_on_trashed_mail_disappears(self, temp_dir):
        """Receipts is m3's alone, and m3 is in the trash."""
        db = self._db(temp_dir)
        assert "Receipts" not in db.get_label_counts()

    def test_restoring_from_trash_restores_the_count(self, temp_dir):
        """Counts are derived, not cached, so a restore is visible immediately."""
        db = self._db(temp_dir)
        db.restore_email(_eid("m3"))
        counts = db.get_label_counts()
        assert counts["Work"] == 4
        assert counts["Receipts"] == 1

    def test_empty_archive_has_no_labels(self, temp_dir):
        """No labels, no sidebar section — and no crash on the subtraction."""
        assert ArchiveDatabase(temp_dir).get_label_counts() == {}


class TestRoleCounts:
    """Tests for get_role_counts, which feeds the sidebar's system entries."""

    DATE = "2024-03-01T10:00:00+00:00"

    def _db(self, temp_dir, rows):
        """Build a database from (provider_id, labels) rows."""
        db = ArchiveDatabase(temp_dir)
        for provider_id, labels in rows:
            email_id = _eid(provider_id)
            db.mark_downloaded(email_id, provider_id, f"{provider_id}.eml", email_date=self.DATE)
            db.index_email(
                email_id=email_id,
                subject=provider_id,
                sender="alice@example.com",
                recipients="user@example.com",
                date_str=self.DATE,
                body="body",
                attachments="",
                labels=labels,
            )
        return db

    def test_stale_state_labels_are_not_counted(self, temp_dir):
        """They record where a message was at capture — no sidebar entry."""
        db = self._db(temp_dir, [("m1", ["INBOX"]), ("m2", ["DRAFT"])])
        counts = db.get_role_counts()
        assert "inbox" not in counts
        assert "drafts" not in counts

    def test_dropping_the_count_does_not_drop_the_label(self, temp_dir):
        """Only the count goes: the archive still holds it, and still finds it."""
        db = self._db(temp_dir, [("m1", ["INBOX"])])
        assert len(db.search("role:inbox")) == 1
        assert len(db.search("label:INBOX")) == 1

    def test_a_folder_named_inbox_still_counts(self, temp_dir):
        """The rule is an exact id match, not a name match — see TASK-26."""
        db = self._db(temp_dir, [("m1", ["Inbox"])])
        assert db.get_role_counts()["inbox"] == 1

    def test_user_labels_named_like_system_folders_still_count(self, temp_dir):
        """'Junk' and 'Trash' must not be swept up by the stale-label rule."""
        db = self._db(temp_dir, [("m1", ["Junk"]), ("m2", ["Trash"])])
        counts = db.get_role_counts()
        assert counts["spam"] == 1
        assert counts["trash"] == 1

    def test_one_message_with_two_spellings_counts_once(self, temp_dir):
        db = self._db(temp_dir, [("m1", ["SENT", "[Gmail]/Sent Mail"])])
        assert db.get_role_counts()["sent"] == 1


class TestSeparateDbDir:
    """Tests for keeping the database outside the archive directory."""

    def test_db_dir_is_created_and_used(self, temp_dir):
        """A db_dir should be created and hold the database file."""
        archive_dir = temp_dir / "archive"
        db_dir = temp_dir / "fast" / "db"

        db = ArchiveDatabase(archive_dir, db_dir=db_dir)

        assert db.db_path == db_dir / "ownmail.db"
        assert db.db_path.exists()
        assert not (archive_dir / "ownmail.db").exists()
        assert archive_dir.is_dir()

    def test_default_places_db_in_archive_dir(self, temp_dir):
        """Without db_dir the database lives alongside the archive."""
        db = ArchiveDatabase(temp_dir)
        assert db.db_path == temp_dir / "ownmail.db"
