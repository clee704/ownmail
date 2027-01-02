"""Search query parser for ownmail.

Parses user-friendly email search queries and translates them into
FTS5 queries + SQL WHERE clauses. Handles validation and error reporting
so users never see raw SQLite FTS5 errors.

Supported syntax:
    invoice                     Full-text search across all fields
    "exact phrase"              These words as typed, without other word forms
    from:alice@example.com      Sender filter (email)
    from:alice                  Sender filter (name, uses FTS)
    to:bob@example.com          Recipient filter (email)
    to:bob                      Recipient filter (name, uses FTS)
    to:@example.com             Recipient filter (domain, uses FTS; from: too)
    subject:meeting             Subject field search (FTS)
    subject:(hotel receipt)     Both words in the subject; also from:, to:, attachment:
    label:inbox                 Label/folder filter
    label:"[Gmail]/All Mail"    Label with spaces/special chars
    role:sent                   Canonical system-label role, any provider spelling
    has:attachment              Emails with attachments
    attachment:pdf              Word in an attachment's file name (filename: is the same)
    before:2024-06-01           Date filter (2024/6/1 and 6/1/2024 are the same)
    after:2024-01-01            Date filter, from midnight in the configured or local time zone
    -keyword                    Exclude emails containing keyword
    invoice OR receipt          Boolean OR (AND is implicit and binds tighter)
    lunch (monday OR tuesday)   Group terms; -(monday OR tuesday) excludes both

Filters that become SQL conditions (addresses, labels, roles, dates, has:, is:)
apply to the whole search, and repeated ones must all match. They cannot be OR
alternatives or go inside parentheses.

Gmail operators that ownmail lacks, such as in: and newer_than:, are errors that
name the ownmail form when there is one. Any other word with a colon is text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from enum import Enum, auto

from ownmail import roles
from ownmail.search_text import exact_prefix, exact_text, has_words, joined_words, search_text


class TokenType(Enum):
    """Types of tokens in search queries."""

    WORD = auto()  # Plain word: invoice
    PHRASE = auto()  # Quoted phrase: "exact phrase"
    FILTER = auto()  # Field filter: from:alice
    NEGATION = auto()  # Negated term: -spam
    OR = auto()  # Boolean OR operator
    LPAREN = auto()  # Left parenthesis (
    RPAREN = auto()  # Right parenthesis )


@dataclass
class Token:
    """A single token from the search query."""

    type: TokenType
    value: str
    field: str = ""  # For FILTER tokens and their groups: from, to, subject, etc.
    negated: bool = False  # For negated filters and groups: -from:alice, -(a OR b)
    quoted: bool = False  # For text filters and negated phrases typed in quotes


@dataclass
class ParsedQuery:
    """Result of parsing a search query.

    Attributes:
        fts_query: Safe FTS5 MATCH string (may be empty)
        where_clauses: SQL WHERE conditions (without leading AND)
        params: Bound parameters for WHERE clauses
        error: Parse error message, if any
    """

    fts_query: str = ""
    where_clauses: list[str] = field(default_factory=list)
    params: list = field(default_factory=list)
    error: str | None = None

    def has_fts(self) -> bool:
        """Return True if there's an FTS query to execute."""
        return bool(self.fts_query.strip())

    def has_error(self) -> bool:
        """Return True if there was a parse error."""
        return self.error is not None


# Limits on one search. 400 words joined by OR take about 8 seconds to rank in an
# index of 60,000 messages, about half of the time limit.
MAX_QUERY_LENGTH = 5000
MAX_QUERY_TERMS = 400

# FTS5 reads only these characters unquoted: ASCII letters, digits, underscore
# and all non-ASCII. Anything else, such as "can't" or "R&D", is a syntax error.
FTS5_BAREWORD = re.compile(r"[A-Za-z0-9_\u0080-\U0010ffff]+")

FTS5_OPERATORS = frozenset({"AND", "OR", "NOT"})

# A prefix that the stemmer can change into letters the word does not start with
RESTEMMED_PREFIX = re.compile(r"[aeiouy][a-z0-9]*(?:y(?:s|ed)?|ings?|iliti(?:es)?)\Z")

# A complete address is looked up exactly; anything less goes to full-text search
FULL_ADDRESS = re.compile(r"[^@\s<>]+@[^@\s<>]+")

# Supported field:value prefixes. A segment whose prefix is neither here nor in
# GMAIL_OPERATORS is treated as a plain word.
KNOWN_FILTERS = frozenset(
    {
        "from",
        "sender",
        "to",
        "recipients",
        "subject",
        "label",
        "tag",
        "role",
        "is",
        "before",
        "after",
        "has",
        "attachment",
        "attachments",
        "filename",
    }
)

# Filters that search the index, where quotes ask for the words as typed
TEXT_FILTERS = frozenset({"from", "to", "subject", "attachment"})

# Gmail operators that ownmail lacks, with the ownmail filter that comes closest
GMAIL_OPERATORS = {
    "in": None,  # Depends on the value; see _gmail_equivalent
    "category": None,
    "cc": "to",
    "bcc": "to",
    "deliveredto": "to",
    "list": "to",
    "older": "before",
    "newer": "after",
    "older_than": "before",
    "newer_than": "after",
    "larger": None,
    "smaller": None,
    "size": None,
    "rfc822msgid": None,
}

# Gmail in: and is: values that name a system folder
GMAIL_FOLDERS = {
    "inbox": "is:active",  # A stored INBOX label can be out of date; see roles.STALE_STATE_LABELS
    "sent": "role:sent",
    "draft": "role:drafts",
    "drafts": "role:drafts",
    "spam": "role:spam",
    "trash": "role:trash",
    "archive": "is:archived",
}

# Gmail in: and is: values for message state, which ownmail does not archive
GMAIL_STATES = frozenset({"read", "unread", "starred", "important", "snoozed", "muted", "chat", "chats"})

# Categories that the Gmail API reports as labels
GMAIL_CATEGORY_LABELS = {
    "primary": "CATEGORY_PERSONAL",
    "social": "CATEGORY_SOCIAL",
    "promotions": "CATEGORY_PROMOTIONS",
    "updates": "CATEGORY_UPDATES",
    "forums": "CATEGORY_FORUMS",
}

FILTER_NAMES = KNOWN_FILTERS | GMAIL_OPERATORS.keys()

FILTER_ALIASES = {
    "sender": "from",
    "recipients": "to",
    "tag": "label",
    "attachments": "attachment",
    "filename": "attachment",
}

# The start of a group for one filter, such as subject:( or -from:(
FILTER_GROUP = re.compile(r"(-?)([a-z]+):\(", re.IGNORECASE)

OR_NEEDS_TERMS = "OR needs a search term on both sides"

# Year first, or month first as Gmail also accepts. Day first is not accepted,
# because 04/05/2024 would then have two meanings.
DATE_PATTERNS = (
    re.compile(r"(?P<year>\d{4})-?(?P<month>\d{2})-?(?P<day>\d{2})"),
    re.compile(r"(?P<year>\d{4})(?P<separator>[-/])(?P<month>\d{1,2})(?P=separator)(?P<day>\d{1,2})"),
    re.compile(r"(?P<month>\d{1,2})/(?P<day>\d{1,2})/(?P<year>\d{4})"),
)


def _quoted_value(query: str, start: int) -> tuple[str, int]:
    """Read a quoted value, including doubled quotes in sender names."""
    match = re.match(r'"((?:[^"]|"")*)"', query[start:])
    if not match:
        return "", -1
    return match.group(1).replace('""', '"'), start + match.end() - 1


def _tokenize(query: str) -> tuple[list[Token], str | None]:
    """Tokenize a search query into structured tokens.

    Returns:
        Tuple of (tokens, error_message). If error_message is set, tokens may be incomplete.
    """
    tokens = []
    i = 0
    query = query.replace("\0", " ").strip()  # SQLite would end the query at NUL

    while i < len(query):
        # Skip whitespace
        while i < len(query) and query[i].isspace():
            i += 1
        if i >= len(query):
            break

        char = query[i]

        # Quoted phrase
        if char == '"':
            phrase, end = _quoted_value(query, i)
            if end == -1:
                # Unclosed quote - find the partial phrase for error message
                partial = query[i + 1 : i + 20]
                if len(query) > i + 20:
                    partial += "..."
                return tokens, f"Unclosed quote after '{partial}'"
            tokens.append(Token(TokenType.PHRASE, phrase))
            i = end + 1
            continue

        # Parentheses
        if char == "(":
            tokens.append(Token(TokenType.LPAREN, "("))
            i += 1
            continue
        if char == ")":
            tokens.append(Token(TokenType.RPAREN, ")"))
            i += 1
            continue

        # Negated group: -(spam OR junk)
        if query.startswith("-(", i):
            tokens.append(Token(TokenType.LPAREN, "(", negated=True))
            i += 2
            continue

        # Group for one filter: subject:(hotel receipt)
        if match := FILTER_GROUP.match(query, i):
            name = match[2].lower()
            field_name = FILTER_ALIASES.get(name, name)
            if field_name in TEXT_FILTERS:
                tokens.append(Token(TokenType.LPAREN, "(", field=field_name, negated=bool(match[1])))
                i = match.end()
                continue

        # Negation (must be followed by a word or quote, not whitespace)
        if char == "-" and i + 1 < len(query) and not query[i + 1].isspace():
            next_char = query[i + 1]

            # Negated phrase: -"exact phrase"
            if next_char == '"':
                phrase, end = _quoted_value(query, i + 1)
                if end == -1:
                    partial = query[i + 2 : i + 22]
                    if len(query) > i + 22:
                        partial += "..."
                    return tokens, f"Unclosed quote after '{partial}'"
                # Negated phrase - add as NEGATION with the phrase value
                tokens.append(Token(TokenType.NEGATION, phrase, quoted=True))
                i = end + 1
                continue

            # Find the word after -
            j = i + 1
            while j < len(query) and not query[j].isspace() and query[j] not in '()"':
                j += 1
            word = query[i + 1 : j]
            if word:
                # Check if it's a negated filter (-from:alice@example.com)
                colon_pos = word.find(":")
                if colon_pos > 0:
                    field_name = word[:colon_pos].lower()
                    field_value = word[colon_pos + 1 :]

                    if field_name in FILTER_NAMES:
                        quoted = not field_value and j < len(query) and query[j] == '"'
                        # Support quoted filter values: -label:"[Gmail]/All Mail"
                        if quoted:
                            field_value, end = _quoted_value(query, j)
                            if end == -1:
                                partial = query[j + 1 : j + 21]
                                if len(query) > j + 21:
                                    partial += "..."
                                return tokens, f"Unclosed quote after '{partial}'"
                            j = end + 1

                        if not field_value and field_name not in GMAIL_OPERATORS:
                            return tokens, f"Empty value for '-{field_name}:' filter"
                        field_name = FILTER_ALIASES.get(field_name, field_name)
                        # Note: has:attachment stays as-is, attachment:pdf stays as-is

                        tokens.append(
                            Token(
                                TokenType.FILTER,
                                field_value,
                                field=field_name,
                                negated=True,
                                quoted=quoted and field_name in TEXT_FILTERS,
                            )
                        )
                        i = j
                        continue

                # Regular negation (not a filter)
                tokens.append(Token(TokenType.NEGATION, word))
            i = j
            continue

        # Word or filter (field:value)
        # Collect until whitespace or special char
        j = i
        while j < len(query) and not query[j].isspace() and query[j] not in '()"':
            j += 1
        segment = query[i:j]

        if not segment:
            i = j + 1
            continue

        # Check if it's OR operator
        if segment.upper() == "OR":
            tokens.append(Token(TokenType.OR, "OR"))
            i = j
            continue

        # Check if it's AND operator (we'll strip these later)
        if segment.upper() == "AND":
            # Skip AND - it's implicit in FTS5
            i = j
            continue

        # Check if it's a filter (field:value)
        colon_pos = segment.find(":")
        if colon_pos > 0:
            field_name = segment[:colon_pos].lower()
            field_value = segment[colon_pos + 1 :]

            if field_name in FILTER_NAMES:
                quoted = not field_value and j < len(query) and query[j] == '"'
                # Support quoted filter values: label:"[Gmail]/All Mail"
                if quoted:
                    field_value, end = _quoted_value(query, j)
                    if end == -1:
                        partial = query[j + 1 : j + 21]
                        if len(query) > j + 21:
                            partial += "..."
                        return tokens, f"Unclosed quote after '{partial}'"
                    j = end + 1

                if not field_value and field_name not in GMAIL_OPERATORS:
                    return tokens, f"Empty value for '{field_name}:' filter"
                field_name = FILTER_ALIASES.get(field_name, field_name)
                # Note: has:attachment stays as-is, attachment:pdf stays as-is

                tokens.append(
                    Token(TokenType.FILTER, field_value, field=field_name, quoted=quoted and field_name in TEXT_FILTERS)
                )
                i = j
                continue

        # Plain word
        tokens.append(Token(TokenType.WORD, segment))
        i = j

    return tokens, None


def _resolve_operator_words(tokens: list[Token]) -> list[Token]:
    """Handle the capitalized words that FTS5 would read as operators.

    NOT excludes the next term, like a minus sign. NEAR before a group is
    dropped, so the group still finds the messages it finds as an operator.
    """
    resolved = []
    negated = False
    for token, following in zip(tokens, [*tokens[1:], None]):
        if token.type == TokenType.WORD and following:
            if token.value == "NEAR" and following.type == TokenType.LPAREN and not following.field:
                continue
            if token.value == "NOT" and following.type not in (TokenType.OR, TokenType.RPAREN):
                negated = True
                continue
        resolved.append(replace(token, negated=True) if negated else token)
        negated = False
    return resolved


def _apply_filter_groups(tokens: list[Token]) -> list[Token]:
    """Turn the plain words and phrases in a group such as subject:(...) into filters of that field."""
    applied = []
    fields = [""]
    for token in tokens:
        if token.type == TokenType.LPAREN:
            fields.append(token.field or fields[-1])
        elif token.type == TokenType.RPAREN:
            fields.pop()
        elif fields[-1] and token.type in (TokenType.WORD, TokenType.PHRASE, TokenType.NEGATION):
            token = Token(
                TokenType.FILTER,
                token.value,
                field=fields[-1],
                negated=token.negated or token.type == TokenType.NEGATION,
                quoted=token.quoted or token.type == TokenType.PHRASE,
            )
        applied.append(token)
    return applied


def _validate_tokens(tokens: list[Token]) -> str | None:
    """Validate token sequence for logical errors.

    Returns error message if invalid, None if valid.
    """
    if not tokens:
        return None

    # Check for OR at start or end
    if tokens[0].type == TokenType.OR:
        return "Search cannot start with OR"
    if tokens[-1].type == TokenType.OR:
        return "Search cannot end with OR"

    # Check for consecutive ORs or OR followed by nothing useful
    for i, token in enumerate(tokens):
        if token.type == TokenType.OR:
            if i + 1 < len(tokens) and tokens[i + 1].type == TokenType.OR:
                return "Invalid: consecutive OR operators"

    # Check parentheses balance
    depth = 0
    for token in tokens:
        if token.type == TokenType.LPAREN:
            depth += 1
        elif token.type == TokenType.RPAREN:
            depth -= 1
            if depth < 0:
                return "Unmatched closing parenthesis"
    if depth > 0:
        return "Unclosed parenthesis"

    return None


def _empty_value(token: Token) -> str:
    """Return the error for a filter, or a group for one, that has no value."""
    return f"Empty value for '{'-' if token.negated else ''}{token.field}:' filter"


def _gmail_equivalent(field: str, value: str, sign: str) -> str:
    """Return a sentence naming the ownmail form of a Gmail filter, or '' if there is none."""
    name = value.lower()
    if any(char.isspace() or char in "()" for char in value):
        value = f'"{value}"'

    if field in ("in", "is"):
        if name in GMAIL_FOLDERS:
            return f"Use '{sign}{GMAIL_FOLDERS[name]}'."
        if name == "anywhere":
            return "A search already covers every folder."
        if name and name not in GMAIL_STATES:
            return f"Use '{sign}label:{value}' with the exact label name."
    elif field == "has":
        return "The only 'has:' filter is 'has:attachment'."
    elif field == "category" and name in GMAIL_CATEGORY_LABELS:
        return f"For mail downloaded through the Gmail API, use '{sign}label:{GMAIL_CATEGORY_LABELS[name]}'."
    elif field in ("older_than", "newer_than"):
        equivalent = GMAIL_OPERATORS[field]
        return f"Use '{equivalent}:' with a date, such as '{equivalent}:2024-01-31'."
    elif equivalent := GMAIL_OPERATORS.get(field):
        covers = ", which finds To, Cc and Bcc recipients" if equivalent == "to" else ""
        return f"Use '{sign if value else ''}{equivalent}:{value}'{covers}."
    return ""


def _unsupported_filter(token: Token) -> str | None:
    """Return the error for a filter that Gmail has and ownmail does not, or None."""
    value = token.value.lower()
    if token.field == "is":
        unsupported = value in GMAIL_STATES or value in GMAIL_FOLDERS
    elif token.field == "has":
        unsupported = value not in ("attachment", "attachments")
    else:
        unsupported = token.field in GMAIL_OPERATORS
    if not unsupported:
        return None
    sign = "-" if token.negated else ""
    parts = [
        f"ownmail does not support '{sign}{token.field}:{token.value}'.",
        _gmail_equivalent(token.field, token.value, sign),
        "To search for the text itself, put it in quotes.",
    ]
    return " ".join(part for part in parts if part)


def _escape_fts5_value(value: str, form=search_text) -> str:
    """Return the FTS5 text that searches for a value in the form the index holds.

    Quotes it unless FTS5 can read it as a bareword, doubling internal quotes.
    Preserves trailing * for prefix matching.
    """
    text = form(value.removesuffix("*"))
    if not value.endswith("*"):
        return _quote_fts5(text)
    prefix = _quote_fts5(text) + "*"
    if RESTEMMED_PREFIX.search(text[-64:]):  # The stemmer leaves longer words alone
        # The stemmer reads pay* as pai*, which misses payment. It drops a
        # final e, so paye* finds words that start with pay.
        return f"({prefix} OR {_quote_fts5(text + 'e')}*)"
    return prefix


def _unquoted_value(value: str) -> str:
    """Return the FTS5 text for a value without quotes, which finds wi-fi as wifi too."""
    fts = _escape_fts5_value(value)
    text = search_text(value)
    joined = joined_words(text)
    # Only a value that is one hyphenated word: wi-fi/ethernet is not a search for wifi
    if not joined or len(re.findall(r"[^\W_]+", text)) != 2:
        return fts
    return f"({fts} OR {_escape_fts5_value(joined[0] + '*' * value.endswith('*'))})"


def _quote_fts5(text: str) -> str:
    if FTS5_BAREWORD.fullmatch(text) and text not in FTS5_OPERATORS:
        return text
    return '"' + text.replace('"', '""') + '"'


def _normalize_date(date_str: str) -> str | None:
    """Return a date in one of DATE_PATTERNS as YYYY-MM-DD, or None if there is no such date."""
    match = next(filter(None, (pattern.fullmatch(date_str) for pattern in DATE_PATTERNS)), None)
    if not match:
        return None
    try:
        return date(int(match["year"]), int(match["month"]), int(match["day"])).isoformat()
    except ValueError:
        return None


def _date_to_utc_iso(date_str: str, tz=None) -> str:
    """Convert a YYYY-MM-DD date to the UTC time of its midnight, to compare with email_date.

    Midnight is in tz, or in the computer's local time zone without one, at the
    offset in force on that date. If a clock change skips or repeats midnight,
    the result is the first moment of that day. The result has no offset suffix,
    because stored dates with and without one must both sort at or after an equal
    time. A date whose midnight Python cannot convert, such as 0001-01-01, is
    returned unchanged.
    """
    try:
        # timestamp reads a datetime without tzinfo as local time. So does astimezone,
        # but Python 3.10 and 3.11 are then an hour off when a clock change skips midnight.
        midnight = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=tz)
        return datetime.fromtimestamp(midnight.timestamp(), timezone.utc).replace(tzinfo=None).isoformat()
    except (ValueError, OverflowError, OSError):
        return date_str


@dataclass
class _Alternative:
    """Terms joined by AND: one side of an OR, or a whole group."""

    terms: list[str] = field(default_factory=list)
    groups: list[str] = field(default_factory=list)
    exclusions: list[str] = field(default_factory=list)
    searchable: bool = False  # A term has a letter or digit

    def is_empty(self) -> bool:
        return not (self.terms or self.groups or self.exclusions)

    def add_term(self, fts: str, value: str, negated: bool) -> None:
        """Add a term given its FTS5 text and the value the user typed."""
        if negated:
            self.exclusions.append(fts)
        elif fts.endswith(")"):
            self.groups.append(fts)
        else:
            self.terms.append(fts)
            self.searchable |= has_words(value)

    def render(self) -> tuple[str, bool]:
        """Return FTS5 text, and whether the alternative matches all messages except that text's."""
        # FTS5 skips a term without letters or digits, such as "&", only when
        # the AND beside it is implicit. It allows no implicit AND beside a group.
        terms = [" ".join(self.terms)] if self.searchable or (self.terms and not self.groups) else []
        if self.exclusions and not (self.searchable or self.groups):
            return " OR ".join(self.exclusions), True
        positive = " AND ".join(terms + self.groups)
        return positive + "".join(f" NOT {exclusion}" for exclusion in self.exclusions), False


def _render_or(alternatives: list[_Alternative]) -> tuple[str, bool]:
    """Join alternatives with OR. The result has the form of _Alternative.render."""
    rendered = [alternative.render() for alternative in alternatives]
    if len(rendered) == 1:
        return rendered[0]
    included = [fts for fts, excludes in rendered if not excludes]
    excluded = [f"({fts})" for fts, excludes in rendered if excludes]
    if not excluded:
        return " OR ".join(included), False
    # a OR -b matches everything except the messages in b that are not in a
    return " AND ".join(excluded) + "".join(f" NOT ({fts})" for fts in included), True


def _close_group(alternatives: list[_Alternative], parent: _Alternative, negated: bool) -> None:
    """Add a finished group to the alternative that contains it."""
    if len(alternatives) == 1 and not negated:
        # Parentheses around plain AND terms change nothing
        group = alternatives[0]
        parent.terms += group.terms
        parent.groups += group.groups
        parent.exclusions += group.exclusions
        parent.searchable |= group.searchable
        return
    if all(alternative.is_empty() for alternative in alternatives):
        return
    fts, excludes = _render_or(alternatives)
    if excludes != negated:
        parent.exclusions.append(f"({fts})")
    elif excludes or any(alternative.searchable or alternative.groups for alternative in alternatives):
        parent.groups.append(f"({fts})")
    else:
        parent.terms.append('""')  # Only punctuation


def parse_query(query: str, tz=None, exact_quotes: bool = False) -> ParsedQuery:
    """Parse a user search query into FTS5 query and SQL WHERE clauses.

    Args:
        query: User's search query string
        tz: Time zone of before:/after: dates (None = the computer's local zone)
        exact_quotes: Match only the words as typed in quoted text. This needs an
            index in one of EXACT_FORMATS; an older one would find nothing.

    Returns:
        ParsedQuery with fts_query, where_clauses, params, and optional error
    """
    if not query or not query.strip():
        return ParsedQuery()
    if len(query) > MAX_QUERY_LENGTH:
        return ParsedQuery(
            error=f"The search is too long: it has {len(query):,} characters, and the limit is {MAX_QUERY_LENGTH:,}"
        )

    # Tokenize
    tokens, error = _tokenize(query)
    if error:
        return ParsedQuery(error=error)
    terms = sum(token.type not in (TokenType.OR, TokenType.LPAREN, TokenType.RPAREN) for token in tokens)
    if terms > MAX_QUERY_TERMS:
        return ParsedQuery(error=f"The search has too many terms: {terms:,}, and the limit is {MAX_QUERY_TERMS:,}")

    # Validate
    error = _validate_tokens(tokens)
    if error:
        return ParsedQuery(error=error)

    tokens = _apply_filter_groups(_resolve_operator_words(tokens))

    # Translate tokens into FTS5 terms and SQL WHERE clauses. The last entry of
    # groups is the innermost open group, as a list of its OR alternatives.
    groups = [[_Alternative()]]
    open_groups = []  # The token that opened each group
    where_clauses = []
    params = []
    quoted_text = exact_text if exact_quotes else search_text

    for index, token in enumerate(tokens):
        current = groups[-1][-1]

        if token.type == TokenType.WORD:
            current.add_term(_unquoted_value(token.value), token.value, token.negated)

        elif token.type == TokenType.PHRASE:
            current.add_term(_quote_fts5(quoted_text(token.value)), token.value, token.negated)

        elif token.type == TokenType.NEGATION:
            escaped = _quote_fts5(quoted_text(token.value)) if token.quoted else _unquoted_value(token.value)
            current.add_term(escaped, token.value, True)

        elif token.type == TokenType.OR:
            groups[-1].append(_Alternative())

        elif token.type == TokenType.LPAREN:
            groups.append([_Alternative()])
            open_groups.append(token)

        elif token.type == TokenType.RPAREN:
            alternatives = groups.pop()
            opening = open_groups.pop()
            if len(alternatives) > 1 and any(alternative.is_empty() for alternative in alternatives):
                return ParsedQuery(error=OR_NEEDS_TERMS)
            if opening.field and alternatives[0].is_empty():
                return ParsedQuery(error=_empty_value(opening))
            _close_group(alternatives, groups[-1][-1], opening.negated)

        elif token.type == TokenType.FILTER:
            field = token.field
            value = token.value
            negated = token.negated
            is_text = False

            if message := _unsupported_filter(token):
                return ParsedQuery(error=message)
            if not value:
                return ParsedQuery(error=_empty_value(token))

            # *@example.com means anyone at that domain
            if field == "to" or (field == "from" and not token.quoted):
                value = re.sub(r"^\*(?=@)", "", value)

            # A trailing * makes a prefix search, except in a quoted sender name
            if field in TEXT_FILTERS:
                if token.quoted and (field == "from" or not value.endswith("*")):
                    escaped = _quote_fts5(quoted_text(value))
                elif token.quoted:
                    escaped = _escape_fts5_value(value, exact_prefix if exact_quotes else search_text)
                else:
                    escaped = _unquoted_value(value)

            if field == "from":
                if FULL_ADDRESS.fullmatch(value):
                    # Email address - exact match on sender_email column
                    if negated:
                        where_clauses.append("e.sender_email != ?")
                    else:
                        where_clauses.append("e.sender_email = ?")
                    params.append(value.lower())
                else:
                    current.add_term(f"sender:{escaped}", value, negated)
                    is_text = True

            elif field == "to":
                if FULL_ADDRESS.fullmatch(value):
                    # Email address - use normalized table
                    # This is handled specially in search() - we set a flag
                    if negated:
                        where_clauses.append("__NOT_RECIPIENT_EMAIL__")
                    else:
                        where_clauses.append("__RECIPIENT_EMAIL__")
                    params.append(value.lower())
                else:
                    # Name or partial address - use FTS on recipients field
                    current.add_term(f"recipients:{escaped}", value, negated)
                    is_text = True

            elif field == "subject":
                # Subject search via FTS
                current.add_term(f"subject:{escaped}", value, negated)
                is_text = True

            elif field == "label":
                # Read/unread was archived as a Gmail label until it was dropped
                # for being stale by construction. Say so, rather than returning
                # an empty result that reads like a broken archive.
                if value in roles.EPHEMERAL_LABELS:
                    return ParsedQuery(
                        error=f"ownmail does not archive read/unread state, so 'label:{value}' is not searchable"
                    )
                # Label filter - use normalized email_labels table for fast indexed lookup
                if negated:
                    where_clauses.append("__NOT_LABEL__")
                else:
                    where_clauses.append("__LABEL__")
                params.append(value)  # Preserve original case for labels like Imported/user@example.com

            elif field == "role":
                # A role covers every provider spelling of one concept, so it
                # resolves to a *set* of labels. Which labels depends on what
                # this archive holds, so database.search does the resolving —
                # see doc-9. Slugs are lower-case by definition in roles.py.
                slug = value.lower()
                if slug not in roles.ROLES:
                    valid = ", ".join(sorted(roles.ROLES))
                    return ParsedQuery(error=f"Unknown role '{value}'. Valid roles: {valid}")
                if negated:
                    where_clauses.append("__NOT_ROLE__")
                else:
                    where_clauses.append("__ROLE__")
                params.append(slug)

            elif field == "is":
                state = value.lower()
                if state not in {"active", "archived"}:
                    return ParsedQuery(error=f"Unknown ownership state '{value}'. Valid states: active, archived")
                where_clauses.append("__NOT_STATE__" if negated else "__STATE__")
                params.append(state)

            elif field in ("before", "after"):
                normalized = _normalize_date(value)
                if normalized is None:
                    return ParsedQuery(
                        error=f"Invalid date format for '{field}:': {value}. "
                        "Use a calendar date such as 2024-01-31, or 01/31/2024 with the month first."
                    )
                earlier = (field == "before") != negated
                where_clauses.append("e.email_date < ?" if earlier else "e.email_date >= ?")
                params.append(_date_to_utc_iso(normalized, tz))

            elif field == "has":
                # Emails with attachments - use has_attachments column in emails table
                if negated:
                    where_clauses.append("e.has_attachments = 0")
                else:
                    where_clauses.append("e.has_attachments = 1")

            elif field == "attachment":
                # Filter by attachment filename/type (e.g., attachment:pdf)
                # Use FTS column search since attachments only in emails_fts
                current.add_term(f"attachments:{escaped}", value, negated)
                is_text = True

            # A filter kept out of the FTS string applies to the whole search.
            # OR and parentheses only group FTS terms, so rejecting the filter
            # there beats answering a different question.
            beside_or = any(t.type == TokenType.OR for t in tokens[max(index - 1, 0) : index + 2])
            if not is_text and (open_groups or beside_or):
                term = f"{'-' if negated else ''}{field}:{value}"
                return ParsedQuery(
                    error=f"'{term}' filters the whole search, so it cannot be used with OR or inside parentheses"
                )

    alternatives = groups[0]
    if len(alternatives) > 1 and any(alternative.is_empty() for alternative in alternatives):
        return ParsedQuery(error=OR_NEEDS_TERMS)
    if alternatives[0].is_empty():
        if tokens and not where_clauses:
            return ParsedQuery(error="Empty parentheses")
        return ParsedQuery(where_clauses=where_clauses, params=params)

    fts_query, excludes = _render_or(alternatives)
    if excludes:
        # FTS5 cannot search for only the absence of a term
        where_clauses.append("e.rowid NOT IN (SELECT rowid FROM emails_fts WHERE emails_fts MATCH ?)")
        params.append(fts_query)
        fts_query = ""
    return ParsedQuery(fts_query=fts_query, where_clauses=where_clauses, params=params)
