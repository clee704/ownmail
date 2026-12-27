"""A word with one hyphen and the same word without it find each other, except in quotes."""

import sqlite3
import time
from contextlib import closing
from unittest.mock import patch

import pytest

from ownmail.archive import EmailArchive
from ownmail.commands import cmd_rebuild
from ownmail.database import ArchiveDatabase
from ownmail.search_text import index_text, joined_words, search_text
from tests.test_exact_quotes import add, found, make_old
from tests.test_spelling import add as add_mail
from tests.test_spelling import offered


@pytest.fixture
def db(tmp_path):
    db = ArchiveDatabase(tmp_path)
    add(db, "hyphen", body="our Wi-Fi network")
    add(db, "joined", body="our wifi network")
    add(db, "spaced", body="our wi fi network")
    add(db, "other", body="our wife, a fine network")
    add(db, "alternative", body="a cable network")
    add(db, "elsewhere", body="wi-fi wifi cable")
    return db


@pytest.mark.parametrize(
    "query,expected",
    [
        ("wi-fi", {"hyphen", "joined", "spaced"}),
        ("WI-FI,", {"hyphen", "joined", "spaced"}),
        ("wi\u2011fi", {"hyphen", "joined", "spaced"}),
        ("wi-fi*", {"hyphen", "joined", "spaced"}),
        ("_wi-fi_", {"hyphen", "joined", "spaced"}),
        ("wi-fi-", {"hyphen", "spaced"}),
        ("wi-fi/network", {"hyphen", "spaced"}),
        ("wi-fi-*", {"hyphen", "spaced"}),
        ("wi-f*", {"hyphen", "joined", "spaced", "other"}),  # Every word that starts with wif
        ("wifi", {"hyphen", "joined"}),
        ("wif*", {"hyphen", "joined", "other"}),
        # An en dash joins separate words
        ("wi\u2013fi", {"hyphen", "spaced"}),
        # Quotes match the words as typed and ignore punctuation
        ('"wi-fi"', {"hyphen", "spaced"}),
        ('"wi fi"', {"hyphen", "spaced"}),
        ('"wifi"', {"joined"}),
        ('"wifi network"', {"joined"}),
    ],
)
def test_hyphenated_and_joined_words_find_each_other(db, query, expected):
    everything = {"hyphen", "joined", "spaced", "other", "alternative"}
    assert found(db, query) - {"elsewhere"} == expected
    assert found(db, f"-{query}") - {"elsewhere"} == everything - expected
    assert found(db, f"network NOT {query}") == everything - expected
    assert found(db, f"network ({query} OR cable)") == expected | {"alternative"}


@pytest.mark.parametrize(
    "field,column",
    [("subject", "subject"), ("from", "sender"), ("to", "recipients"), ("attachment", "attachments")],
)
def test_filters_match_both_spellings_in_their_column(tmp_path, field, column):
    db = ArchiveDatabase(tmp_path)
    add(db, "hyphen", **{column: "Scan_E-Ticket_2.pdf"})
    add(db, "joined", **{column: "eticket.pdf"})
    add(db, "body", body="e-ticket eticket")
    assert found(db, f"{field}:e-ticket") == found(db, f"{field}:eticket") == {"hyphen", "joined"}
    assert found(db, f"-{field}:e-ticket") == found(db, f"-{field}:eticket") == {"body"}
    assert found(db, f'{field}:"eticket"') == {"joined"}
    assert found(db, f'{field}:"e-ticket*"') == {"hyphen"}
    assert found(db, f"{field}:--e-ticket") == {"hyphen"}
    if field != "from":  # A star in a quoted sender name has no meaning
        assert found(db, f'{field}:"e-tick*"') == {"hyphen"}


@pytest.mark.parametrize(
    "query,matching,other",
    [
        ("10-12", "pages 10-12", "1012"),
        ("2024-10-12", "on 2024-10-12", "20241012"),
        ("12-jan-2024", "on 12-Jan-2024", "12jan2024"),
        ("555-0100", "call 555-0100", "5550100"),
        ("AB-1234", "order AB-1234", "AB1234"),
        ("covid-19", "covid-19", "covid19"),
        ("state-of-the-art", "a state-of-the-art lab", "stateoftheart"),
        # Another address, not another spelling
        ("my-shop.com", "see my-shop.com", "myshop.com"),
        ("@my-shop", "ana@my-shop", "ana@myshop"),
    ],
)
def test_numbers_codes_and_addresses_match_as_before(tmp_path, query, matching, other):
    db = ArchiveDatabase(tmp_path)
    add(db, "matching", body=matching, sender=matching)
    add(db, "other", body=other, sender=other)
    assert found(db, query) == found(db, f"from:{query}") == {"matching"}
    assert found(db, f"-{query}") == {"other"}
    joined = "".join(char for char in other.split()[-1] if char.isalnum())
    if any(char.isdigit() for char in joined) or query == "state-of-the-art":
        assert found(db, joined) == {"other"}


@pytest.mark.parametrize("address", ["ana@my-shop.test", "ana@my-shop", "my-shop@example.com", "www.my-shop.test"])
def test_an_address_is_not_joined(tmp_path, address):
    db = ArchiveDatabase(tmp_path)
    other = address.replace("-", "")
    add(db, "hyphen", sender=f"Ana <{address}>", body=address)
    add(db, "joined", sender=f"Ana <{other}>", body=other)
    for query in ("myshop", "from:myshop", "from:@myshop"):
        assert found(db, query) == {"joined"}
        assert found(db, f"-{query}") == {"hyphen"}
    hyphenated = address.removesuffix(".test").removesuffix(".com") if "@" in address else address
    assert found(db, hyphenated) == {"hyphen"}
    assert found(db, f"-{hyphenated}") == {"joined"}


def test_a_star_makes_both_spellings_a_prefix(tmp_path):
    db = ArchiveDatabase(tmp_path)
    add(db, "hyphen", body="wi-fing")
    add(db, "joined", body="wifixyz")
    assert found(db, "wi-fi*") == {"hyphen", "joined"}
    assert found(db, "wi-fi") == found(db, "wi-fi\uff0a") == set()  # FTS5 reads a fullwidth star as punctuation


@pytest.mark.parametrize(
    "text,expected",
    [
        ("(e-mail)/wi-fi's", ["email", "wifi"]),
        ("wi-\nfi wi-\r\nfi", ["wifi", "wifi"]),
        ("wi\u2010fi", ["wifi"]),
        ("pre- and post-war -- a - b", ["postwar"]),
        ("a-b-c --a-b a-b- x1-b a-1b wi\u2013fi", []),
        ("и-мейл", ["имейл"]),
        ("our wi-fi. wi-fi/ethernet _wi-fi_ ...wi-fi...", ["wifi"] * 4),
        ("ana@my-shop my-shop@example my-shop.example www.my-shop", []),
        # A longer word that is wrapped at a hyphen. A line of dashes is not a word.
        ("high-\nspeed-rail day-\r\nto-day up\u2010\nto-date 12-\nab-cd", []),
        ("----\ne-mail", ["email"]),
        # The letters beside a combining mark are only part of a word
        ("ई-मेल онла\u0301йн-банк по-ру\u0301сски תֵּל-אָבִיב", []),
    ],
)
def test_only_two_parts_of_letters_are_joined(text, expected):
    assert joined_words(search_text(text)) == expected


def test_joined_words_do_not_form_a_phrase(tmp_path):
    db = ArchiveDatabase(tmp_path)
    add(db, "apart", body="wi-fi here and e-mail there")
    add(db, "adjacent", body="wifi email")
    assert found(db, "wifi/email") == {"adjacent"}


def test_an_older_index_finds_what_it_found_before(tmp_path):
    archive = EmailArchive(tmp_path / "archive", {})
    add_mail(archive, tmp_path, "The wi-fi is down.", subject="Wi-Fi")
    add_mail(archive, tmp_path, "The wifi is down.", subject="Wifi")
    make_old(archive.db)
    assert len(found(archive.db, "wi-fi")) == 2
    assert len(found(archive.db, "wifi")) == 1
    assert len(found(archive.db, "subject:wi-fi*")) == 2
    assert len(found(archive.db, 'subject:"wi-fi*"')) == 1


def test_an_index_without_joined_words_keeps_exact_quotes(tmp_path):
    archive = EmailArchive(tmp_path / "archive", {})
    with patch("ownmail.search_text.joined_words", return_value=[]):
        for body in ("The wi-fi hotel.", "The wifi hotels.", "boating", "boats", "The bloat."):
            add_mail(archive, tmp_path, body)
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        conn.execute("UPDATE sync_state SET value = '3' WHERE key = 'search_index'")
    assert archive.db.has_outdated_index()
    assert len(found(archive.db, '"hotel"')) == 1
    assert len(found(archive.db, "wi-fi")) == 2
    assert len(found(archive.db, "wifi")) == 1
    # No message contains boat as typed, although boats has its stem
    assert offered(archive, '"boat"') == '"bloat"'
    cmd_rebuild(archive)
    assert not archive.db.has_outdated_index()
    assert len(found(archive.db, "wifi")) == 2
    assert len(found(archive.db, '"hotel"')) == 1


def test_a_suggestion_can_be_a_joined_word(tmp_path):
    archive = EmailArchive(tmp_path / "archive", {})
    add_mail(archive, tmp_path, "Send an e-mail.")
    assert offered(archive, "emial") == "email"
    assert offered(archive, '"emial"') is None  # In quotes, email would find nothing


@pytest.mark.parametrize("part", ["a" * 50, "wi-", "wi-fi ", "-", "a-\n"], ids=repr)
def test_hyphens_are_read_in_linear_time(part):
    text = part * (2_000_000 // len(part))
    started = time.process_time()
    prepared = index_text(text)
    assert time.process_time() - started < 10
    assert len(prepared) < 4 * len(text)


def test_an_index_of_the_previous_format_keeps_exact_quotes(tmp_path):
    archive = EmailArchive(tmp_path / "archive", {})
    for body in ("One hotel.", "Two hotels."):
        add_mail(archive, tmp_path, body)
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        conn.execute("UPDATE sync_state SET value = '4' WHERE key = 'search_index'")
    assert archive.db.has_outdated_index()
    assert len(found(archive.db, '"hotel"')) == 1
