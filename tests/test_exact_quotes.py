"""Quoted text finds only the words as typed, and unquoted text still finds their other forms."""

import sqlite3
import time
import unicodedata
from contextlib import closing

import pytest

from ownmail.active_search import search
from ownmail.archive import EmailArchive
from ownmail.commands import cmd_rebuild
from ownmail.database import ArchiveDatabase
from ownmail.search_text import index_text, search_text
from tests.conftest import create_test_app
from tests.test_live_sync import MailServer, cache_message, message
from tests.test_search_text import add, found
from tests.test_spelling import add as add_mail
from tests.test_spelling import offered

LONG = "a" * 70


@pytest.mark.parametrize(
    "query,matching,other",
    [
        ('"reservation"', "Your RESERVATION.", "All rights reserved"),
        ('"meet"', "we meet", "meeting meets"),
        ('"meeting"', "a meeting", "we meet"),
        ('"hotel reservation"', "my hotel reservation today", "hotel reserved, hotels reservation"),
        ('"hotel reservation"', "hotel-reservation", "hotel reserved for a reservation at the hotel"),
        ('"hotel reservation"', "Hotel: reservation", "reservation hotel"),
        ('"hotel reservation"', "hotel\nreservation", "hotel room reservation"),
        # The copies follow the text, whose last word must not continue into the first copy
        ('"meeting hotel"', "meeting hotel", "hotel meeting"),
        ('"meeting meeting"', "meeting meeting", "meeting"),
        # Differences that are not word forms
        ('"cafe tables"', "CAFÉ tables", "café table"),
        ('"вода"', "во\u0301да", "воды"),
        ('"заказ принят"', "заказ\u0332 принят", "заказы принят"),
        ('"старая"', "с\u0336т\u0336арая", "старые"),
        ('"мой"', "мо\u0438\u0332\u0306", "мои"),
        ('"東京 hotels"', "東京hotels", "東京 hotel"),
        ('"東京"', "新東京駅", "京東 東の京"),
        ('"ประชุม"', "การประชุม", "ประชม"),
        ('"room 12"', "room 12", "rooms 12, room 123"),
        ('"bookings@example.com"', "write to bookings@example.com", "booking@example.com"),
        (f'"{LONG}s book"', f"{LONG}s book", f"{LONG} book {LONG}s books"),
        # A star in a quoted phrase has no meaning
        ('"meet*"', "meet", "meeting"),
    ],
)
def test_quotes_find_only_the_words_as_typed(tmp_path, query, matching, other):
    db = ArchiveDatabase(tmp_path)
    add(db, "matching", body=matching)
    add(db, "other", body=other)
    assert found(db, query) == {"matching"}
    assert found(db, f"-{query}") == {"other"}


@pytest.mark.parametrize("field,column", [("subject", "subject"), ("attachment", "attachments")])
def test_quotes_are_exact_in_a_filter(tmp_path, field, column):
    db = ArchiveDatabase(tmp_path)
    add(db, "matching", **{column: "hotel meeting"})
    add(db, "other", **{column: "hotels meet"}, body="hotel meeting")
    assert found(db, f'{field}:"meeting"') == found(db, f'{field}:"hotel meeting"') == {"matching"}
    assert found(db, f'-{field}:"meeting"') == {"other"}
    assert found(db, f"{field}:meeting") == {"matching", "other"}


@pytest.mark.parametrize("field,column", [("to", "recipients"), ("subject", "subject"), ("attachment", "attachments")])
def test_a_star_in_a_quoted_filter_completes_only_the_last_word(tmp_path, field, column):
    db = ArchiveDatabase(tmp_path)
    for text in (
        "hotel meeting",
        "hotel meetup",
        "hotels meeting",
        "hotel payment",
        "hotel ratings",
        "new capabilities",
        "hotel ข้า",
    ):
        add(db, text, **{column: text})
    assert found(db, f'{field}:"hotel meet*"') == {"hotel meeting", "hotel meetup"}
    assert found(db, f'{field}:"hotel meetin*"') == {"hotel meeting"}
    assert found(db, f'{field}:"hotel pay*"') == {"hotel payment"}
    # Words that the stemmer changes to letters they do not start with
    assert found(db, f'{field}:"hotel ratings*"') == {"hotel ratings"}
    assert found(db, f'{field}:"new capabilities*"') == {"new capabilities"}
    assert found(db, f'{field}:"hotel ข้*"') == {"hotel ข้า"}
    assert found(db, f'{field}:"meetin*"') == {"hotel meeting", "hotels meeting"}


def test_direction_controls_are_not_part_of_a_word(tmp_path):
    """Some senders put them around names."""
    db = ArchiveDatabase(tmp_path)
    add(db, "isolate", body="\u2066meeting\u2069")
    add(db, "mark", body="\u061cmeeting\u061c")
    for query in ("meeting", '"meeting"', "meetin*", '"\u2066meeting\u2069"'):
        assert found(db, query) == {"isolate", "mark"}


@pytest.mark.parametrize(
    "text",
    [
        "".join(f"заказ{chr(code)}ы " for code in range(0x300, 0x370)),
        " ".join(f"a{char}b{char} {char}c" for char in map(chr, range(0x110000)) if unicodedata.category(char) == "Cf"),
        "с\u0336т\u0336арая й\u0301 ё е\u0308 ї и\u0332\u0306",
        "Ｓtraße CAFÉ Łódź ﬁn Acme™ 2½ x² snake_case can't R&D a.b@example.com",
        "東京hotel ข้า ကို ភាសា 회의록 हिन्दी",
        "icon\ue000 \ue001icon 📅meeting📅",
        f"{LONG}ing meetings",
    ],
    ids=["marks", "format characters", "Cyrillic", "Latin", "other scripts", "signs", "long word"],
)
def test_the_copy_has_the_same_words_as_the_text(text):
    """FTS5 must split the marked copy where it splits the text, or phrases and prefixes miss it."""

    def tokens(value):
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE VIRTUAL TABLE words USING fts5(text, tokenize='unicode61')")
            conn.execute("INSERT INTO words VALUES (?)", (value,))
            conn.execute("CREATE VIRTUAL TABLE vocabulary USING fts5vocab(words, 'instance')")
            return [row[0] for row in conn.execute("SELECT term FROM vocabulary ORDER BY offset")]

    words = tokens(search_text(text))
    assert words
    assert tokens(index_text(text)) == [*words, "\ue001", *(f"{word}\ue000" for word in words)]


@pytest.mark.parametrize(
    "field,column,starred",
    # A star has no meaning in a quoted sender name
    [("from", "sender", {"other"}), ("to", "recipients", {"matching", "other"})],
)
def test_quotes_are_exact_in_a_name(tmp_path, field, column, starred):
    db = ArchiveDatabase(tmp_path)
    add(db, "matching", **{column: '"Rivers, Ana" <ana@example.com>'})
    add(db, "other", **{column: "River Ana <river@example.org>"})
    assert found(db, f'{field}:"rivers ana"') == found(db, f'{field}:"@example.com"') == {"matching"}
    assert found(db, f'-{field}:"rivers"') == {"other"}
    assert found(db, f'{field}:"river*"') == starred
    assert found(db, f"{field}:rivers") == {"matching", "other"}


def test_a_star_before_a_quoted_domain_means_anyone_there(tmp_path):
    db = ArchiveDatabase(tmp_path)
    add(db, "matching", recipients="ana@example.com")
    add(db, "other", recipients="ana@example.org")
    assert found(db, 'to:"*@example.com"') == {"matching"}


def test_quotes_combine_with_other_terms(tmp_path):
    db = ArchiveDatabase(tmp_path)
    for key, body in {"meeting": "meeting hotel", "meet": "meet hotels", "lunch": "lunch"}.items():
        add(db, key, body=body)
    assert found(db, '"meeting" hotels') == {"meeting"}
    assert found(db, '"meeting" OR lunch') == {"meeting", "lunch"}
    assert found(db, 'hotel ("meet" OR "lunch")') == {"meet"}
    assert found(db, 'hotel -("meet" OR "lunch")') == {"meeting"}
    assert found(db, 'hotel NOT "meet"') == {"meeting"}


def test_punctuation_without_quotes_keeps_other_word_forms(tmp_path):
    """ownmail quotes such a value for FTS5, although the reader did not."""
    db = ArchiveDatabase(tmp_path)
    add(db, "message", subject="year-ends", body="book-meetings")
    assert found(db, "year-end") == found(db, "subject:year-end") == found(db, "books-meeting") == {"message"}


def make_old(db):
    """Put the index in the form of format 2, whose copies cover only some words."""

    def old_form(text):
        text = (text or "").lower()
        return f"{text} \ue000 meeting\ue000" if "meeting" in text else text

    with closing(sqlite3.connect(db.db_path)) as conn, conn:
        conn.execute("DROP TABLE emails_fts")
        conn.execute(
            "CREATE VIRTUAL TABLE emails_fts USING fts5(subject, sender, recipients, body, attachments,"
            " content='', tokenize='porter unicode61')"
        )
        conn.create_function("old_form", 1, old_form)
        conn.execute(
            "INSERT INTO emails_fts(rowid, subject, sender, body) SELECT rowid, old_form(subject),"
            " old_form(sender), old_form(snippet) FROM emails"
        )
        conn.execute("UPDATE sync_state SET value = '2' WHERE key = 'search_index'")


def test_an_older_index_matches_word_forms_until_the_rebuild(tmp_path):
    archive = EmailArchive(tmp_path / "archive", {})
    add_mail(archive, tmp_path, "The hotel meeting.", subject="Hotels note")
    add_mail(archive, tmp_path, "We meet in hotels.")
    make_old(archive.db)
    notice = "ownmail rebuild"

    def page():
        return create_test_app(archive).test_client().get("/search?q=%22hotel%22").get_data(as_text=True)

    assert len(search(archive, '"hotel"')) == len(search(archive, '"meet"')) == 2
    assert len(search(archive, 'subject:"note"')) == 2
    assert len(search(archive, 'subject:"hotel not*"')) == 1
    assert search(archive, '-"hotel"') == []
    assert notice in page()
    add_mail(archive, tmp_path, "A hotel lunch.")  # Indexed in the new form
    assert len(search(archive, '"hotel"')) == 3
    cmd_rebuild(archive)
    assert notice not in page()
    assert len(search(archive, '"hotel"')) == 2
    assert len(search(archive, '"meet"')) == len(search(archive, '"hotel meeting"')) == 1
    assert len(search(archive, "hotel")) == 3
    assert search(archive, 'subject:"hotel not*"') == []
    assert len(search(archive, 'subject:"hotels not*"')) == 1


def test_each_index_is_searched_in_its_own_form(tmp_path):
    archive = EmailArchive(tmp_path / "archive", {})
    add_mail(archive, tmp_path, "Stored hotels.")
    make_old(archive.db)
    for word in ("hotel", "hotels"):
        raw = f"Subject: {word}\nFrom: a@example.com\nDate: Mon, 14 Sep 2026 10:00:00 +0000\n\nHi".encode()
        active = message(word, raw=raw)
        cache_message(archive, MailServer([active]), active)
    assert {row[2] for row in search(archive, '"hotel"')} == {"hotel", "Note"}
    make_old(archive.active_cache().db)
    assert {row[2] for row in search(archive, '"hotel"')} == {"hotel", "hotels", "Note"}


@pytest.mark.parametrize("old", [False, True], ids=["current index", "older index"])
@pytest.mark.parametrize(
    "query,expected",
    [
        # The index also holds the stem mortgag, which is closer to mortag
        ('"mortag payment"', '"mortgage payment"'),
        ('"mortage"', '"mortgage"'),
        ('subject:"mortage"', 'subject:"mortgage"'),
    ],
)
def test_a_misspelled_word_in_quotes_is_corrected(tmp_path, old, query, expected):
    archive = EmailArchive(tmp_path / "archive", {})
    add_mail(archive, tmp_path, "Your mortgage payment is due.", subject="Mortgage")
    if old:
        make_old(archive.db)
    assert offered(archive, query) == expected


def test_a_suggestion_in_quotes_finds_mail_with_that_word(tmp_path):
    """More frequent stems one letter away belong to words that the quoted search would not find."""
    archive = EmailArchive(tmp_path / "archive", {})
    for body in ("boating", "boats", "coating", "coats", "moats", "two moats", "The bloat."):
        add_mail(archive, tmp_path, body)
    assert offered(archive, '"loat"') == '"bloat"'


def test_a_quoted_word_in_an_older_index_is_not_misspelled(tmp_path):
    archive = EmailArchive(tmp_path / "archive", {})
    for body in ("A boat.", "A goat and a zebra."):
        add_mail(archive, tmp_path, body)
    make_old(archive.db)
    assert offered(archive, '"boat" zebra') is None


def test_a_stem_in_quotes_is_not_offered_when_the_phrase_has_other_forms(tmp_path):
    archive = EmailArchive(tmp_path / "archive", {})
    add_mail(archive, tmp_path, "Your mortgage payments are due.")
    assert offered(archive, '"mortag payment"') is None


def test_long_text_is_prepared_in_linear_time():
    text = "Meeting notes, " * 100_000 + "a" * 1_500_000 + "и\u0301" * 500_000
    started = time.process_time()
    prepared = index_text(text)
    assert time.process_time() - started < 10
    assert len(prepared) < 2.5 * len(text)
