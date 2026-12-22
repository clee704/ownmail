"""Result sets for groups, exclusions and OR, through ArchiveDatabase.search.

The archive holds one message for each combination of three words. A message's
name lists the first letters of its words, and "none" has no word:

- apple: received in January 2024. The others were received in March.
- pear: sent by Ann. The others were sent by Bob.
- fig: labeled Work.
"""

import pytest

from ownmail.database import ArchiveDatabase
from ownmail.query import parse_query

WORDS = {"a": "apple", "p": "pear", "f": "fig"}
NAMES = ["none", "a", "p", "f", "ap", "af", "pf", "apf"]


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    db = ArchiveDatabase(tmp_path_factory.mktemp("boolean"))
    for name in NAMES:
        words = [word for letter, word in WORDS.items() if letter in name and name != "none"]
        date = "2024-01-15T00:00:00+00:00" if "apple" in words else "2024-03-15T00:00:00+00:00"
        db.mark_downloaded(name, name, f"{name}.eml", email_date=date)
        db.index_email(
            name,
            "Basket",
            "Ann <ann@example.com>" if "pear" in words else "Bob <bob@example.com>",
            "reader@example.com",
            date,
            " and ".join(words),
            "",
            labels=["Work"] if "fig" in words else ["Home"],
        )
    return db


def found(db, query, **options):
    return {row[0] for row in db.search(query, _raise_fts_errors=True, **options)}


@pytest.mark.parametrize(
    "query,expected",
    [
        # Groups before, after and between other terms
        ("apple (pear OR fig)", "ap af apf"),
        ("(pear OR fig) apple", "ap af apf"),
        ("(apple) (pear)", "ap apf"),
        ("(apple OR pear) (pear OR fig)", "p ap af pf apf"),
        ("apple (pear OR fig) basket", "ap af apf"),
        ("(apple pear) fig", "apf"),
        # Nested groups
        ("fig (apple (pear OR fig))", "af apf"),
        ("((apple) OR (pear fig))", "a ap af pf apf"),
        # Exclusions apply wherever they stand
        ("-apple pear", "p pf"),
        ("pear -apple fig", "pf"),
        ("pear -apple -fig", "p"),
        ("-apple (pear OR fig)", "p f pf"),
        ("(-apple pear) fig", "pf"),
        # Exclusions with nothing to search for
        ("-apple", "none p f pf"),
        ("-apple -pear", "none f"),
        ("(-apple) -pear", "none f"),
        ("(-apple) pear", "p pf"),
        # Negated groups
        ("pear -(apple OR fig)", "p"),
        ("pear -(apple fig)", "p ap pf"),
        ("-(apple OR fig)", "none p"),
        ("-(apple fig) pear", "p ap pf"),
        ("-(-apple)", "a ap af apf"),
        ("-(apple -fig)", "none p f af pf apf"),
        ("-(apple (pear OR fig))", "none a p f pf"),
        # AND binds tighter than OR
        ("apple pear OR fig", "f ap af pf apf"),
        ("fig OR apple pear", "f ap af pf apf"),
        ("pear OR fig -apple", "p f ap pf apf"),
        ("-apple pear OR fig", "p f af pf apf"),
        ("apple AND (pear OR fig)", "ap af apf"),
        # An exclusion as an OR alternative
        ("apple OR -fig", "none a p ap af apf"),
        ("-apple OR -fig", "none a p f ap pf"),
        ("-apple OR -fig OR pear", "none a p f ap pf apf"),
        ("fig (apple OR -pear)", "f af apf"),
        # NOT in capitals has always worked like a minus sign
        ("pear NOT apple", "p pf"),
        ("NOT apple pear", "p pf"),
        ("pear NOT (apple OR fig)", "p"),
        # NEAR was read as an FTS5 operator, so its group must still match
        ("NEAR(apple pear)", "ap apf"),
        # Punctuation and empty groups beside a group are ignored
        ("apple & (pear OR fig)", "ap af apf"),
        ("& (pear OR fig)", "p f ap af pf apf"),
        ("(&) apple (pear OR fig)", "ap af apf"),
        ("(& OR !) apple", "a ap af apf"),
        ("apple() -()", "a ap af apf"),
        ("&", ""),
        # Fields inside groups and exclusions
        ("(from:ann OR subject:fig) apple", "ap apf"),
        ("-from:ann -(subject:pear OR fig)", "none a"),
    ],
)
def test_groups_and_exclusions(db, query, expected):
    assert found(db, query) == set(expected.split())


@pytest.mark.parametrize(
    "query,expected",
    [
        ("-apple label:Work", "f pf"),
        ("label:Work -apple", "f pf"),
        ("-apple -label:Work", "none p"),
        ("-apple from:ann@example.com", "p pf"),
        ("-fig before:2024-02-01", "a ap"),
        ("after:2024-02-01 -fig from:ann@example.com", "p"),
        ("-pear label:Work after:2024-02-01 from:bob@example.com", "f"),
        ("label:Work before:2024-02-01 -pear to:reader@example.com -from:ann@example.com", "af"),
        ("label:Work -(pear OR basket) after:2024-02-01", ""),
        ("before:2024-02-01 (pear OR fig) label:Work from:ann@example.com", "apf"),
        ("-apple NOT label:Work", "none p"),
    ],
)
@pytest.mark.parametrize("sort", ["relevance", "date_desc", "date_asc"])
def test_exclusions_with_filters(db, query, expected, sort):
    """Bound values of text, label, date and address filters stay with their conditions."""
    assert found(db, query, sort=sort) == set(expected.split())


@pytest.mark.parametrize("query", ["(apple OR)", "(OR apple)", "apple OR ()", "() OR apple"])
def test_or_needs_a_term_on_each_side(query):
    assert "OR needs" in parse_query(query).error


@pytest.mark.parametrize("query", ["()", "-()", "(())"])
def test_empty_parentheses_alone_are_an_error(query):
    """Without an error, a query with no terms would list every message."""
    assert parse_query(query).error == "Empty parentheses"


@pytest.mark.parametrize("query", ["pear -(apple label:Work)", "apple OR NOT label:Work"])
def test_whole_search_filters_stay_out_of_negated_groups_and_or(query):
    assert "label:Work' filters the whole search" in parse_query(query).error


@pytest.mark.parametrize(
    "query,expected",
    [("apple NOT", ""), ("apple AND*", "ap af apf"), ("apple from:NOT", ""), ("apple -OR", "a ap af apf")],
)
def test_operator_words_can_be_search_terms(db, query, expected):
    assert found(db, query) == set(expected.split())


def test_deeply_nested_groups_are_searchable(db):
    assert found(db, "(" * 2000 + "apple" + ")" * 2000) == {"a", "ap", "af", "apf"}


@pytest.mark.parametrize("query", ["apple{}", "-(apple{})"])
def test_expression_too_large_for_fts5_is_an_invalid_search(db, query):
    query = query.format("".join(f" -word{n}" for n in range(300)))

    assert db.search(query) == []
    with pytest.raises(ValueError, match="Invalid search"):
        db.search(query, _raise_fts_errors=True)
