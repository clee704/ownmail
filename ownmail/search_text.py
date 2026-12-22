"""Prepare text for the FTS5 index, and search values for matching it.

FTS5 splits text at spaces and punctuation, ignores case and some accents, and
stems English words. That leaves mail unfound when spellings differ in other
ways, when a script has no spaces, or when a prefix is longer than the stem.
Indexed text and search values both pass through here, so they meet in one form.

Only the index holds this form. Stored subjects, senders and snippets keep the
spelling of the message. An index written before a change here no longer matches
searches fully, so raise INDEX_FORMAT with every change.
"""

import re
import unicodedata

INDEX_FORMAT = "2"

# Ends a copy of a word that the stemmer must leave alone. FTS5 reads a private
# use character as a letter, and _fold keeps it out of mail and searches.
_MARK = "\ue000"

# Letters that Unicode does not split into a base letter and a mark
_LETTERS = str.maketrans(
    {"æ": "ae", "ð": "d", "ø": "o", "þ": "th", "đ": "d", "ħ": "h", "ı": "i", "ł": "l", "œ": "oe", _MARK: " "}
)

# Accents, except on Cyrillic letters, where й and ї are letters of their own.
# Russian ё is often written е. Marks of other scripts are outside this range.
_ACCENTS = re.compile("(?<=\u0435)\u0308|(?<![\u0400-\u052f])[\u0300-\u036f]+")

# Thai, Lao, Burmese, Khmer, Japanese, Chinese and Korean. Korean has spaces,
# but attaches particles to its words.
_UNSPACED = re.compile(
    "[\u0e00-\u0eff\u1000-\u109f\u1100-\u11ff\u1780-\u17ff\u3005-\u3007\u3040-\u30ff\u3100-\u312f\u31f0-\u31ff"
    "\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7a3\uf900-\ufaff\U00020000-\U0003ffff]"
)

# The stemmer changes only words of 3 to 64 bytes
_WORD = re.compile(r"(?<![^\W_])[a-z0-9]{3,64}(?![^\W_])")

# Endings that can leave a stem shorter than a prefix of the word. The stemmer
# also checks word length, so a few of these words get a copy they do not need.
_INFLECTED = re.compile(
    r"(?:ing|(?:([a-z])\1|a[lnt]t?|ent|er|i[cvz]?|ion|[uy])ed|eer|al|ic|izer|ator|[ae]n(?:t|c[ey])|[st]ion|(?<!y)ou|ism"
    r"|ity|ies|ous|ful|ness(?:es)?|[ai]ble|ate|i[vz]e|(?:al|b|e|ent|ous)ly)s?\Z"
)


def _fold(text: str) -> str:
    """Drop case, accents and other differences between spellings of one word."""
    if text.isascii():
        return text.lower()
    # A sign such as ™ or ½ stays apart from the word or number before it.
    signs = {
        ord(char): f" {expanded} "
        for char in set(text)
        if unicodedata.category(char) in ("So", "No") and (expanded := unicodedata.normalize("NFKC", char)) != char
    }
    text = unicodedata.normalize("NFKC", text.translate(signs)).casefold()
    text = _ACCENTS.sub("", unicodedata.normalize("NFD", text).translate(_LETTERS))
    return unicodedata.normalize("NFC", text)


def search_text(value: str) -> str:
    """Return a search value as the index spells it.

    Each character of a script without spaces becomes a word, so a quoted value
    finds it anywhere in a sentence.
    """
    return _UNSPACED.sub(r" \g<0> ", _fold(value)).strip()


def index_text(text: str | None) -> str:
    """Return text for one index column, followed by unstemmed copies of its inflected words.

    The index holds stems, so 'meetin*' misses 'meeting', stored as 'meet'. It
    finds the copy. Whole words never match a copy.
    """
    text = search_text(text or "")
    words = dict.fromkeys(_WORD.findall(text))
    return " ".join([text, *(word + _MARK for word in words if _INFLECTED.search(word))])
