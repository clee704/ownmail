"""Groups for one text filter, such as subject:(hotel reservation), through ArchiveDatabase.search."""

import pytest

from ownmail.database import ArchiveDatabase
from ownmail.query import parse_query

MESSAGES = {
    # name: (subject, sender, recipients, body, attachments)
    "phrase": (
        "Hotel reservation",
        "Ann Lee <ann@example.com>",
        "Bob Ray <bob@example.com>",
        "flight",
        "hotel map.pdf",
    ),
    "forms": ("Reservations: your hotel", "Ann Ray <ray@example.com>", "Ann <ann@example.org>", "", "map.png"),
    "adjacent": ("Hotel reservations", "Bob <bob@example.org>", "Lee <lee@example.com>", "", ""),
    "split": ("Hotel", "Lee <lee@example.com>", "Ann <ann@example.com>", "reservation", "hotel.pdf"),
    "body": ("Flight", "Ray <ray@example.org>", "Lee <lee@example.com>", "hotel reservation", ""),
}


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    db = ArchiveDatabase(tmp_path_factory.mktemp("filter-groups"))
    for name, (subject, sender, recipients, body, attachments) in MESSAGES.items():
        date = "2024-01-15T00:00:00+00:00"
        db.mark_downloaded(name, name, f"{name}.eml", email_date=date)
        db.index_email(name, subject, sender, recipients, date, body, attachments)
    return db


def found(db, query):
    assert parse_query(query).error is None
    return {row[0] for row in db.search(query, _raise_fts_errors=True)}


@pytest.mark.parametrize(
    "query,expected",
    [
        ("subject:(hotel reservation)", "phrase forms adjacent"),
        ("-subject:(hotel reservation)", "split body"),
        ("NOT subject:(hotel reservation)", "split body"),
        ("subject:(reservation OR flight)", "phrase forms adjacent body"),
        ("-subject:(reservation OR flight)", "split"),
        ("subject:(hotel -reservation)", "split"),
        ("subject:(hotel NOT reservation)", "split"),
        ("subject:(hotel (reservation OR flight))", "phrase forms adjacent"),
        ("subject:(hotel -(reservation OR flight))", "split"),
        ("subject:(() hotel)", "phrase forms adjacent split"),
        ("subject:(rese* AND hotel)", "phrase forms adjacent"),
        # The filter ends with its group
        ("subject:(hotel) flight", "phrase"),
        ("flight subject:( hotel )", "phrase"),
        ("subject:(flight) OR filename:(map hotel)", "phrase body"),
        # A filter inside the group keeps its own field
        ("subject:(hotel from:bob)", "adjacent"),
        ("from:(ann OR bob) to:(ann)", "forms"),
        ("from:(ann -lee)", "forms"),
        ("to:(@example.com -ann)", "phrase adjacent body"),
        ("attachment:(hotel pdf)", "phrase split"),
        # NEAR is an ordinary word here, although it is dropped before a plain group
        ("NEAR subject:(hotel)", ""),
    ],
)
def test_words_in_a_group_are_searched_in_its_field(db, query, expected):
    assert found(db, query) == set(expected.split())


@pytest.mark.parametrize(
    "group,filters",
    [
        ('subject:("hotel reservation")', 'subject:"hotel reservation"'),
        ('subject:(-"hotel reservation" hotel)', '-subject:"hotel reservation" subject:hotel'),
        ('subject:("hotel rese*")', 'subject:"hotel rese*"'),
        ('from:("Ann Lee")', 'from:"Ann Lee"'),
        ("from:(*@example.org)", "from:*@example.org"),
        ('to:("*@example.org")', 'to:"*@example.org"'),
        ("SENDER:(ann lee)", "from:ann from:lee"),
        ("recipients:(ann example)", "to:ann to:example"),
        ("attachments:(map hotel)", "attachment:map attachment:hotel"),
    ],
)
def test_a_group_finds_what_repeated_filters_find(db, group, filters):
    assert found(db, group) == found(db, filters) != set()


@pytest.mark.parametrize(
    "query,error",
    [
        ("subject:()", "Empty value for 'subject:' filter"),
        ("-subject:(()) flight", "Empty value for '-subject:' filter"),
        ("hotel subject:(NOT ())", "Empty value for 'subject:' filter"),
        ("hotel subject:(NEAR ())", "Empty value for 'subject:' filter"),
        ('subject:(NOT "")', "Empty value for '-subject:' filter"),
        ('from:(ann "")', "Empty value for 'from:' filter"),
        ("hotel -sender:( )", "Empty value for '-from:' filter"),
        ("label:(Work Home)", "Empty value for 'label:' filter"),
        ("subject:(hotel", "Unclosed parenthesis"),
        ("subject:(hotel OR)", "OR needs a search term on both sides"),
        (
            "from:(ann@example.com OR bob@example.org)",
            "'from:ann@example.com' filters the whole search, so it cannot be used with OR or inside parentheses",
        ),
        (
            'from:("*@example.org")',
            "'from:*@example.org' filters the whole search, so it cannot be used with OR or inside parentheses",
        ),
    ],
)
def test_invalid_groups_are_errors(query, error):
    assert parse_query(query).error == error
