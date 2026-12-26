"""Suggest a spelling for a search that found nothing.

The index holds word stems, so its vocabulary cannot be shown to a reader. The
suggestion instead tries each one-letter change of the typed word as a search,
which costs the same on a small and a large index, and then reads a message it
finds to get a word as it is written there.
"""

import re
import sqlite3
from contextlib import closing
from difflib import get_close_matches
from pathlib import Path
from string import ascii_lowercase

from ownmail.active_search import search_matches
from ownmail.parser import EmailParser
from ownmail.search_text import exact_text, joined_words, search_text

# The index column that each text filter searches
_COLUMNS = {
    "from": "sender:",
    "sender": "sender:",
    "to": "recipients:",
    "recipients": "recipients:",
    "subject": "subject:",
    "attachment": "attachments:",
    "attachments": "attachments:",
    "filename": "attachments:",
}

# One term of a query, as ownmail.query splits it
_TERM = re.compile(r'(?P<negated>-)?(?:(?P<field>\w+):)?(?:"(?P<phrase>(?:[^"]|"")*)"|(?P<word>[^\s()"]+))')

# A word with only punctuation around it. A prefix search (mortg*), an address
# or a code such as AB-12 is not a word to correct.
_WORD = re.compile(r"(?<!\S)[^\w\s]*(\w+)[^\w\s*]*(?!\S)")

# Latin letters, as the index folds them. A shorter word is one letter away from
# too many others, so it is neither corrected nor offered.
_CORRECTABLE = re.compile(r"[a-z]{4,24}")

# Bounds on the work for one search
_MAX_UNKNOWN_WORDS = 3
_MAX_CANDIDATES = 3
_MAX_LISTED = 20
_MAX_READ = 3


def suggest_query(archive, query: str, links: dict[str, str], tz=None) -> str | None:
    """Return the query with one misspelled word corrected, or None.

    Only a query that finds a message is returned. links comes from
    active_search.archive_links.
    """
    cache = archive.active_cache()
    databases = [archive.db, cache.db] if cache else [archive.db]
    unknown = 0
    for start, end, column, quoted in _query_words(query):
        word = search_text(query[start:end])
        if not _CORRECTABLE.fullmatch(word) or _count(databases, column, [word], quoted):
            continue
        unknown += 1
        if unknown > _MAX_UNKNOWN_WORDS:
            break
        # In quotes, a word as typed comes before a stem, which can lead to a word further away
        for exact in (True, False) if quoted else (True,):
            counts = _count(databases, column, _one_change(word), quoted and exact)
            for candidate in sorted(counts, key=lambda word: (-counts[word], word))[:_MAX_CANDIDATES]:
                matches = search_matches(
                    archive,
                    query[:start] + candidate + query[end:],
                    links,
                    sort="date_desc",
                    tz=tz,
                    limit=_MAX_LISTED,
                    exact_quotes=exact,
                )
                written = _as_written(archive, [match[0] for match in matches], word, candidate)
                if not written:
                    continue
                corrected = query[:start] + written + query[end:]
                if exact or search_matches(archive, corrected, links, sort="date_desc", tz=tz, limit=1):
                    return corrected
    return None


def _query_words(query: str):
    """Yield the start, end and index column of each word that the query asks for, and whether it is in quotes."""
    for term in _TERM.finditer(query):
        field = (term["field"] or "").lower()
        if term["negated"] or (field and field not in _COLUMNS):
            continue
        group = "word" if term["phrase"] is None else "phrase"
        for word in _WORD.finditer(term[group]):
            offset = term.start(group)
            yield offset + word.start(1), offset + word.end(1), _COLUMNS.get(field, ""), group == "phrase"


def _count(databases: list, column: str, words: list[str], exact: bool) -> dict[str, int]:
    """Add up the messages that a search for each word finds in the archive and the Active cache."""
    totals = {}
    for database in databases:
        form = exact_text if exact and database.has_exact_words() else search_text
        terms = {column + form(word): word for word in words}
        for term, count in database.count_terms(list(terms)).items():
            totals[terms[term]] = totals.get(terms[term], 0) + count
    return totals


def _one_change(word: str) -> list[str]:
    """Return the words made by adding, dropping, replacing or swapping one letter."""
    changed = set()
    for i in range(len(word) + 1):
        left, right = word[:i], word[i:]
        changed.update(left + letter + right for letter in ascii_lowercase)
        if right:
            changed.add(left + right[1:])
            changed.update(left + letter + right[1:] for letter in ascii_lowercase)
        if len(right) > 1:
            changed.add(left + right[1] + right[0] + right[2:])
    return [other for other in sorted(changed - {word}) if _CORRECTABLE.fullmatch(other)]


def _as_written(archive, email_ids: list[str], typed: str, candidate: str) -> str | None:
    """Return the candidate, or a form of it close to the typed word, if a message contains it.

    A candidate can match the index because it equals a stem, as mortgag does.
    """
    files = []
    for email_id in email_ids:
        row = archive.get_readable_email(email_id)
        try:
            path = archive.archive_dir / Path(row[1])
            files.append((path.stat().st_size, path))
        except (OSError, TypeError):
            continue
    forms = set()
    for _, path in sorted(files)[:_MAX_READ]:
        parsed = EmailParser.parse_file(filepath=path)
        text = " ".join(parsed.get(key) or "" for key in ("subject", "sender", "recipients", "body", "attachments"))
        text = search_text(text)
        words = {word for word in re.findall(r"[^\W_]+", text) + joined_words(text) if _CORRECTABLE.fullmatch(word)}
        if candidate in words:
            return candidate
        forms.update(word for word in words if word[:3] == candidate[:3])
    close = get_close_matches(typed, _same_stem(forms, candidate), n=1, cutoff=0.8)
    return close[0] if close else None


def _same_stem(words: set[str], candidate: str) -> list[str]:
    """Return the words that a search for the candidate finds."""
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE VIRTUAL TABLE words USING fts5(word, tokenize='porter unicode61')")
        conn.executemany("INSERT INTO words VALUES (?)", ((word,) for word in sorted(words)))
        return [row[0] for row in conn.execute("SELECT word FROM words WHERE words MATCH ?", (candidate,))]
