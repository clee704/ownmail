"""Prepare text for the FTS5 index, and search values for matching it.

FTS5 splits text at spaces and punctuation, ignores case and some accents, and
stems English words. That leaves mail unfound when spellings differ in other
ways, when a script has no spaces, or when a prefix is longer than the stem.
Indexed text and search values both pass through here, so they meet in one form.

Only the index holds this form. Stored subjects, senders and snippets keep the
spelling of the message. An index written before a change here no longer matches
searches fully, so raise INDEX_FORMAT with every change. Raise it too when parsing
gives other text for the same message, so that `ownmail rebuild` reads all mail again.
"""

import re
import unicodedata

INDEX_FORMAT = "5"

# Formats with a marked copy of every word, which exact quotes need. Format 3
# lacks the joined words. Both 3 and 4 can hold hidden text of HTML mail and lack
# the name of a file that is a whole message.
EXACT_FORMATS = frozenset({"3", "4", INDEX_FORMAT})

# Ends the copy of a word as typed, which the stemmer then leaves alone. FTS5 reads
# private use characters as letters, so _fold removes them: mail uses them for icons.
_MARK = "\ue000"
# Stands before the copies and each joined word, so that no phrase runs from one part to another
_BREAK = "\ue001"
_PRIVATE = re.compile("[\ue000-\uf8ff\U000f0000-\U0010ffff]")

# Letters that Unicode does not split into a base letter and a mark
_LETTERS = str.maketrans({"æ": "ae", "ð": "d", "ø": "o", "þ": "th", "đ": "d", "ħ": "h", "ı": "i", "ł": "l", "œ": "oe"})

# FTS5 continues a word after these marks and splits it at the others, such as an
# underline or a strikethrough, so the others are dropped.
_JOINING_MARKS = {*range(0x300, 0x305), *range(0x306, 0x30D), 0x30F, 0x311, 0x31B, *range(0x323, 0x329)}
_JOINING_MARKS |= {0x32D, 0x32E, 0x330, 0x331}
_LETTERS |= dict.fromkeys(set(range(0x300, 0x370)) - _JOINING_MARKS)

# Accents, except on Cyrillic letters, where й and ї are letters of their own.
# Russian ё is often written е. Marks of other scripts are outside this range.
_ACCENTS = re.compile("(?<=\u0435)\u0308|(?<![\u0400-\u052f])[\u0300-\u036f]+")

# Thai, Lao, Burmese, Khmer, Japanese, Chinese and Korean. Korean has spaces,
# but attaches particles to its words.
_UNSPACED = re.compile(
    "[\u0e00-\u0eff\u1000-\u109f\u1100-\u11ff\u1780-\u17ff\u3005-\u3007\u3040-\u30ff\u3100-\u312f\u31f0-\u31ff"
    "\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7a3\uf900-\ufaff\U00020000-\U0003ffff]{1,4096}"  # Bounded to save memory
)

# FTS5 drops the vowel and tone marks of Thai, Lao, Burmese and Khmer, which tell
# words apart. A private use character stands for each one.
_VOWELS_AND_TONES = {
    code: chr(code + 0xE000)
    for block in (range(0x0E00, 0x0F00), range(0x1000, 0x10A0), range(0x1780, 0x1800))
    for code in block
    if unicodedata.category(chr(code)).startswith("M")
}

# A word as FTS5 splits text, or one of the vowel and tone marks above. FTS5 drops
# an accent that _fold left on a Cyrillic letter, and the word continues after it.
_WORD = re.compile("[^\\W_](?:[^\\W_]|[\u0300-\u036f])*|[\ue002-\uf8ff]")

# Two parts with one hyphen, such as wi-fi, which are also written as one word.
# Numbers, codes and longer chains, as in dates and links, are not. _fold turns a
# non-breaking hyphen into U+2010. An en dash joins separate words. A word beside @
# or a dot inside a name is part of an address: my-shop.com is not myshop.com.
_HYPHENATED = re.compile(
    "(?<![^\\W_])(?<![-\u2010@])(?<![^\\W_]\\.)(?<![^\\W_][-\u2010]\n)(?<![^\\W_][-\u2010]\r\n)"
    "([^\\W\\d_]+)[-\u2010](?:\r?\n)?([^\\W\\d_]+)"
    "(?![^\\W_]|[-\u2010@]|\\.[^\\W_])"
)


def _fold(text: str) -> str:
    """Drop case, accents and other differences between spellings of one word."""
    if text.isascii():
        return text.lower()
    # NFKC would join the letters of a sign such as ™, and the digits of ½ or ²,
    # to the word or number before them. FTS5 reads signs as spaces, and also most
    # invisible format characters, but keeps those that isolate a text direction.
    signs = {
        ord(char): " " if category in ("So", "Cf") else f" {unicodedata.normalize('NFKC', char)} "
        for char in set(text)
        if (category := unicodedata.category(char)) in ("So", "Cf", "No")
    }
    text = unicodedata.normalize("NFKC", _PRIVATE.sub(" ", text).translate(signs)).casefold()
    text = _ACCENTS.sub("", unicodedata.normalize("NFD", text).translate(_LETTERS))
    return unicodedata.normalize("NFC", text)


def search_text(value: str) -> str:
    """Return a search value as the index spells it.

    Each character of a script without spaces becomes a word, so a quoted value
    finds it anywhere in a sentence.
    """
    return _UNSPACED.sub(lambda run: f" {' '.join(run[0].translate(_VOWELS_AND_TONES))} ", _fold(value)).strip()


def has_words(value: str) -> bool:
    """Return whether FTS5 finds a word in a search value, rather than only punctuation."""
    return any(char.isalnum() or _PRIVATE.match(char) for char in search_text(value))


def exact_text(value: str) -> str:
    """Return a search value in the form that finds only the words as typed, without other forms of them."""
    return _mark_words(search_text(value))


def exact_prefix(value: str) -> str:
    """Return the value of a prefix search that finds all words but the last only as typed."""
    before, _, after = exact_text(value).rpartition(_MARK)
    return before + after


def joined_words(text: str) -> list[str]:
    """Return the hyphenated words of a folded text without their hyphens, such as wifi for wi-fi."""
    return [match[1] + match[2] for match in _HYPHENATED.finditer(text) if not _touches_mark(text, match)]


def _touches_mark(text: str, match: re.Match) -> bool:
    """Return whether a match is a fragment of a word that has a combining mark."""
    beside = text[max(match.start() - 1, 0) : match.start()] + text[match.end() : match.end() + 1]
    return any(unicodedata.category(char).startswith("M") for char in beside)


def index_text(text: str | None) -> str:
    """Return text for one index column, followed by a marked copy of all its words in order.

    The index holds stems, so it cannot tell 'meeting' from 'meet'. The copies
    keep each word as typed: a quoted phrase is a phrase of marked words, and
    'meetin*' finds the copy of 'meeting'. Other searches never match a copy.

    Joined words come last, so that 'wifi' finds 'wi-fi'. They have no mark,
    because quotes match only the words as typed.
    """
    text = search_text(text or "")
    copies = _mark_words(text)
    if copies == text:
        return text
    return f" {_BREAK} ".join([text, copies, *joined_words(text)])


def _mark_words(text: str) -> str:
    return _WORD.sub(rf"\g<0>{_MARK}", text)
