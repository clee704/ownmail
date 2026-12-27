"""Tests for the search query parser."""

import re
import sqlite3
import string
from contextlib import closing
from zoneinfo import ZoneInfo

import pytest

from ownmail.query import (
    ParsedQuery,
    Token,
    TokenType,
    _escape_fts5_value,
    _normalize_date,
    _tokenize,
    _validate_tokens,
    parse_query,
)


class TestTokenize:
    """Tests for the tokenizer."""

    def test_simple_word(self):
        """Test tokenizing a simple word."""
        tokens, error = _tokenize("invoice")
        assert error is None
        assert len(tokens) == 1
        assert tokens[0].type == TokenType.WORD
        assert tokens[0].value == "invoice"

    def test_multiple_words(self):
        """Test tokenizing multiple words (implicit AND)."""
        tokens, error = _tokenize("invoice report")
        assert error is None
        assert len(tokens) == 2
        assert tokens[0].type == TokenType.WORD
        assert tokens[0].value == "invoice"
        assert tokens[1].type == TokenType.WORD
        assert tokens[1].value == "report"

    def test_quoted_phrase(self):
        """Test tokenizing a quoted phrase."""
        tokens, error = _tokenize('"exact phrase"')
        assert error is None
        assert len(tokens) == 1
        assert tokens[0].type == TokenType.PHRASE
        assert tokens[0].value == "exact phrase"

    def test_unclosed_quote(self):
        """Test that unclosed quotes return an error."""
        tokens, error = _tokenize('"unclosed phrase')
        assert error is not None
        assert "Unclosed quote" in error

    def test_filter_from(self):
        """Test tokenizing from: filter."""
        tokens, error = _tokenize("from:alice@example.com")
        assert error is None
        assert len(tokens) == 1
        assert tokens[0].type == TokenType.FILTER
        assert tokens[0].field == "from"
        assert tokens[0].value == "alice@example.com"

    def test_filter_to(self):
        """Test tokenizing to: filter."""
        tokens, error = _tokenize("to:bob@example.com")
        assert error is None
        assert len(tokens) == 1
        assert tokens[0].type == TokenType.FILTER
        assert tokens[0].field == "to"
        assert tokens[0].value == "bob@example.com"

    def test_filter_sender_normalized(self):
        """Test that sender: is normalized to from:."""
        tokens, error = _tokenize("sender:alice")
        assert error is None
        assert tokens[0].field == "from"

    def test_filter_label(self):
        """Test tokenizing label: filter."""
        tokens, error = _tokenize("label:inbox")
        assert error is None
        assert tokens[0].type == TokenType.FILTER
        assert tokens[0].field == "label"
        assert tokens[0].value == "inbox"

    def test_filter_tag_normalized(self):
        """Test that tag: is normalized to label:."""
        tokens, error = _tokenize("tag:important")
        assert error is None
        assert tokens[0].field == "label"

    def test_filter_before(self):
        """Test tokenizing before: filter."""
        tokens, error = _tokenize("before:2024-06-01")
        assert error is None
        assert tokens[0].type == TokenType.FILTER
        assert tokens[0].field == "before"
        assert tokens[0].value == "2024-06-01"

    def test_filter_after(self):
        """Test tokenizing after: filter."""
        tokens, error = _tokenize("after:2024-01-01")
        assert error is None
        assert tokens[0].type == TokenType.FILTER
        assert tokens[0].field == "after"
        assert tokens[0].value == "2024-01-01"

    def test_filter_has_attachment(self):
        """Test tokenizing has:attachment filter."""
        tokens, error = _tokenize("has:attachment")
        assert error is None
        assert tokens[0].type == TokenType.FILTER
        assert tokens[0].field == "has"
        assert tokens[0].value == "attachment"

    def test_filter_empty_value_error(self):
        """Test that empty filter values return an error."""
        tokens, error = _tokenize("from:")
        assert error is not None
        assert "Empty value" in error

    def test_negation(self):
        """Test tokenizing negation."""
        tokens, error = _tokenize("-spam")
        assert error is None
        assert len(tokens) == 1
        assert tokens[0].type == TokenType.NEGATION
        assert tokens[0].value == "spam"

    def test_negated_from_filter(self):
        """Test tokenizing negated from: filter."""
        tokens, error = _tokenize("-from:alice@example.com")
        assert error is None
        assert len(tokens) == 1
        assert tokens[0].type == TokenType.FILTER
        assert tokens[0].field == "from"
        assert tokens[0].value == "alice@example.com"
        assert tokens[0].negated is True

    def test_negated_to_filter(self):
        """Test tokenizing negated to: filter."""
        tokens, error = _tokenize("-to:bob@example.com")
        assert error is None
        assert len(tokens) == 1
        assert tokens[0].type == TokenType.FILTER
        assert tokens[0].field == "to"
        assert tokens[0].value == "bob@example.com"
        assert tokens[0].negated is True

    def test_negated_label_filter(self):
        """Test tokenizing negated label: filter."""
        tokens, error = _tokenize("-label:spam")
        assert error is None
        assert len(tokens) == 1
        assert tokens[0].type == TokenType.FILTER
        assert tokens[0].field == "label"
        assert tokens[0].value == "spam"
        assert tokens[0].negated is True

    def test_negated_phrase(self):
        """Test tokenizing negated phrase."""
        tokens, error = _tokenize('-"exact phrase"')
        assert error is None
        assert len(tokens) == 1
        assert tokens[0].type == TokenType.NEGATION
        assert tokens[0].value == "exact phrase"

    def test_negated_empty_filter_error(self):
        """Test that empty negated filter values return an error."""
        tokens, error = _tokenize("-from:")
        assert error is not None
        assert "Empty value" in error
        assert "-from:" in error

    def test_or_operator(self):
        """Test tokenizing OR operator."""
        tokens, error = _tokenize("invoice OR receipt")
        assert error is None
        assert len(tokens) == 3
        assert tokens[0].type == TokenType.WORD
        assert tokens[1].type == TokenType.OR
        assert tokens[2].type == TokenType.WORD

    def test_and_stripped(self):
        """Test that AND is stripped (implicit in FTS5)."""
        tokens, error = _tokenize("invoice AND receipt")
        assert error is None
        assert len(tokens) == 2
        assert tokens[0].value == "invoice"
        assert tokens[1].value == "receipt"

    def test_parentheses(self):
        """Test tokenizing parentheses."""
        tokens, error = _tokenize("(invoice OR receipt)")
        assert error is None
        assert len(tokens) == 5
        assert tokens[0].type == TokenType.LPAREN
        assert tokens[4].type == TokenType.RPAREN

    def test_complex_query(self):
        """Test tokenizing a complex query."""
        tokens, error = _tokenize('from:alice@test.com "quarterly report" invoice OR receipt -spam')
        assert error is None
        assert len(tokens) == 6
        assert tokens[0].type == TokenType.FILTER
        assert tokens[1].type == TokenType.PHRASE
        assert tokens[2].type == TokenType.WORD
        assert tokens[3].type == TokenType.OR
        assert tokens[4].type == TokenType.WORD
        assert tokens[5].type == TokenType.NEGATION


class TestValidateTokens:
    """Tests for token validation."""

    def test_valid_query(self):
        """Test valid token sequence passes."""
        tokens, _ = _tokenize("invoice receipt")
        error = _validate_tokens(tokens)
        assert error is None

    def test_or_at_start_error(self):
        """Test OR at start returns error."""
        tokens, _ = _tokenize("OR invoice")
        error = _validate_tokens(tokens)
        assert "start with OR" in error

    def test_or_at_end_error(self):
        """Test OR at end returns error."""
        tokens, _ = _tokenize("invoice OR")
        error = _validate_tokens(tokens)
        assert "end with OR" in error

    def test_consecutive_or_error(self):
        """Test consecutive ORs return error."""
        tokens = [
            Token(TokenType.WORD, "invoice"),
            Token(TokenType.OR, "OR"),
            Token(TokenType.OR, "OR"),
            Token(TokenType.WORD, "receipt"),
        ]
        error = _validate_tokens(tokens)
        assert "consecutive OR" in error

    def test_unmatched_closing_paren_error(self):
        """Test unmatched closing paren returns error."""
        tokens = [
            Token(TokenType.WORD, "invoice"),
            Token(TokenType.RPAREN, ")"),
        ]
        error = _validate_tokens(tokens)
        assert "closing parenthesis" in error

    def test_unclosed_paren_error(self):
        """Test unclosed paren returns error."""
        tokens = [
            Token(TokenType.LPAREN, "("),
            Token(TokenType.WORD, "invoice"),
        ]
        error = _validate_tokens(tokens)
        assert "Unclosed parenthesis" in error


class TestEscapeFTS5Value:
    """Tests for FTS5 value escaping."""

    def test_plain_word_not_escaped(self):
        """Test plain word is not modified."""
        assert _escape_fts5_value("invoice") == "invoice"

    def test_email_address_quoted(self):
        """Test email address with @ is quoted."""
        result = _escape_fts5_value("alice@example.com")
        assert result == '"alice@example.com"'

    def test_hyphenated_word_quoted(self):
        """Test hyphenated word is quoted."""
        result = _escape_fts5_value("year-end")
        assert result == '"year-end"'

    def test_internal_quotes_escaped(self):
        """Test internal quotes are escaped."""
        result = _escape_fts5_value('o"brien')
        assert result == '"o""brien"'

    def test_whitespace_quoted(self):
        """Test value with whitespace is quoted."""
        result = _escape_fts5_value("exact phrase")
        assert result == '"exact phrase"'

    def test_prefix_matching_unquoted(self):
        """Test prefix matching with * stays unquoted."""
        result = _escape_fts5_value("meet*")
        assert result == "meet*"

    def test_prefix_matching_special_chars(self):
        """Test prefix with special chars only quotes prefix."""
        result = _escape_fts5_value("year-end*")
        assert result == '"year-end"*'

    def test_punctuation_never_reaches_fts5_as_syntax(self):
        """A stray operator character would turn the whole search into an error."""
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE VIRTUAL TABLE mail USING fts5(body)")
            conn.execute("INSERT INTO mail VALUES ('left right')")
            for char in string.punctuation:
                match = _escape_fts5_value(f"left{char}right")
                found = conn.execute("SELECT count(*) FROM mail WHERE mail MATCH ?", (match,)).fetchone()[0]
                assert found == 1, f"{char!r} became {match}"


class TestNormalizeDate:
    """Tests for date normalization."""

    def test_iso_format(self):
        """Test ISO format is normalized."""
        assert _normalize_date("2024-06-15") == "2024-06-15"

    def test_compact_format(self):
        """Test compact format is normalized."""
        assert _normalize_date("20240615") == "2024-06-15"

    def test_slash_format(self):
        """Gmail writes dates with slashes."""
        assert _normalize_date("2024/06/15") == "2024-06-15"

    @pytest.mark.parametrize(
        "text", ["2024/4/6", "2024-4-6", "2024/04/6", "4/6/2024", "04/06/2024"], ids=lambda text: text.replace("/", ".")
    )
    def test_dates_without_leading_zeros_or_with_the_month_first(self, text):
        assert _normalize_date(text) == "2024-04-06"

    @pytest.mark.parametrize(
        "text",
        ["16/04/2004", "04-16-2004", "4/16/04", "2024/4-6", "2024-02-30", "2/29/2023", "2024461", "0000-01-01"],
        ids=lambda text: text.replace("/", "."),
    )
    def test_ambiguous_and_impossible_dates_are_rejected(self, text):
        assert _normalize_date(text) is None

    def test_slash_format_is_validated(self):
        assert _normalize_date("2024/13/01") is None

    def test_invalid_month(self):
        """Test invalid month returns None."""
        assert _normalize_date("2024-13-01") is None

    def test_invalid_day(self):
        """Test invalid day returns None."""
        assert _normalize_date("2024-06-32") is None

    def test_invalid_format(self):
        """Test invalid format returns None."""
        assert _normalize_date("not-a-date") is None


class TestParseQuery:
    """Tests for the full query parser."""

    def test_simple_term(self):
        """Test parsing simple term."""
        result = parse_query("invoice")
        assert result.error is None
        assert result.fts_query == "invoice"
        assert not result.where_clauses

    def test_phrase(self):
        """Test parsing phrase."""
        result = parse_query('"exact phrase"')
        assert result.error is None
        assert result.fts_query == '"exact phrase"'

    def test_from_email_filter(self):
        """Test from: with email becomes SQL WHERE."""
        result = parse_query("from:alice@test.com")
        assert result.error is None
        assert "e.sender_email = ?" in result.where_clauses
        assert "alice@test.com" in result.params
        assert result.fts_query == ""

    def test_from_name_filter(self):
        """Test from: with name becomes FTS."""
        result = parse_query("from:alice")
        assert result.error is None
        assert "sender:alice" in result.fts_query

    def test_to_email_filter(self):
        """Test to: with email becomes special marker."""
        result = parse_query("to:bob@test.com")
        assert result.error is None
        assert "__RECIPIENT_EMAIL__" in result.where_clauses
        assert "bob@test.com" in result.params

    def test_subject_filter(self):
        """Test subject: filter becomes FTS."""
        result = parse_query("subject:meeting")
        assert result.error is None
        assert "subject:" in result.fts_query

    def test_label_filter(self):
        """Test label: filter uses marker for indexed lookup."""
        result = parse_query("label:inbox")
        assert result.error is None
        assert "__LABEL__" in result.where_clauses
        assert "inbox" in result.params  # Preserved as-is for case-insensitive SQL match

    def test_unread_label_is_rejected(self):
        """Read/unread is not archived, so say so instead of matching nothing."""
        result = parse_query("label:UNREAD")
        assert result.error is not None
        assert "read/unread" in result.error
        assert result.where_clauses == []

    def test_negated_unread_label_is_rejected(self):
        """-label:UNREAD is built on the same false premise."""
        result = parse_query("-label:UNREAD")
        assert result.error is not None
        assert "read/unread" in result.error

    def test_differently_cased_unread_is_a_real_folder(self):
        """An IMAP folder named 'Unread' is archive content and stays searchable."""
        result = parse_query("label:Unread")
        assert result.error is None
        assert "__LABEL__" in result.where_clauses
        assert "Unread" in result.params

    def test_role_filter(self):
        """role: defers resolution to the DB, which knows this archive's labels."""
        result = parse_query("role:sent")
        assert result.error is None
        assert "__ROLE__" in result.where_clauses
        assert result.params == ["sent"]

    def test_role_slug_is_case_insensitive(self):
        """Role slugs are a closed lower-case set, so casing is the user's business."""
        result = parse_query("role:SENT")
        assert result.error is None
        assert result.params == ["sent"]

    def test_negated_role_filter(self):
        """-role:spam has to be handled, not silently ignored."""
        result = parse_query("-role:spam")
        assert result.error is None
        assert "__NOT_ROLE__" in result.where_clauses
        assert result.params == ["spam"]

    def test_unknown_role_is_an_error_listing_the_valid_ones(self):
        """An empty result set would read as 'archive has no sent mail'."""
        result = parse_query("role:starred")
        assert result.error is not None
        assert "starred" in result.error
        assert "sent" in result.error  # lists the valid slugs
        assert result.where_clauses == []

    def test_archive_is_not_a_role(self):
        """TASK-114: Archive folders are searched with label:."""
        assert "Unknown role 'archive'" in parse_query("role:archive").error

    def test_two_roles_both_survive(self):
        """Each role term must produce its own marker, not overwrite the last."""
        result = parse_query("role:inbox role:sent")
        assert result.error is None
        assert result.where_clauses == ["__ROLE__", "__ROLE__"]
        assert result.params == ["inbox", "sent"]

    def test_before_filter(self):
        """Test before: filter becomes SQL WHERE."""
        result = parse_query("before:2024-06-01", tz=ZoneInfo("UTC"))
        assert result.error is None
        assert "e.email_date < ?" in result.where_clauses
        assert result.params == ["2024-06-01T00:00:00"]

    def test_after_filter(self):
        """Test after: filter becomes SQL WHERE."""
        result = parse_query("after:2024-01-01", tz=ZoneInfo("UTC"))
        assert result.error is None
        assert "e.email_date >= ?" in result.where_clauses
        assert result.params == ["2024-01-01T00:00:00"]

    def test_invalid_date_error(self):
        """Test invalid date returns error."""
        result = parse_query("before:not-a-date")
        assert result.error is not None
        assert "Invalid date" in result.error

    def test_has_attachment(self):
        """Test has:attachment filter uses has_attachments column."""
        result = parse_query("has:attachment")
        assert result.error is None
        assert "e.has_attachments = 1" in result.where_clauses

    def test_has_attachments_plural(self):
        """Test has:attachments (plural) also works."""
        result = parse_query("has:attachments")
        assert result.error is None
        assert "e.has_attachments = 1" in result.where_clauses

    def test_attachment_type_filter(self):
        """Test attachment:type uses FTS column search."""
        result = parse_query("attachment:pdf")
        assert result.error is None
        assert "attachments:pdf" in result.fts_query

    def test_negated_attachment_type_filter(self):
        """Test -attachment:type uses FTS NOT."""
        result = parse_query("invoice -attachment:exe")
        assert result.error is None
        assert result.fts_query == "invoice NOT attachments:exe"

    @pytest.mark.parametrize(
        "query,fts_query",
        [("filename:pdf", "attachments:pdf"), ("invoice -filename:exe", "invoice NOT attachments:exe")],
    )
    def test_filename_is_an_alias_for_attachment(self, query, fts_query):
        """Gmail's filename: operator searches attachment names."""
        assert parse_query(query).fts_query == fts_query

    @pytest.mark.parametrize("domain", ["@example.com", "*@example.com"])
    @pytest.mark.parametrize("field,column", [("from", "sender"), ("to", "recipients")])
    def test_domain_only_address_uses_fts(self, field, column, domain):
        """A domain is not a complete address, so an exact lookup would find nothing."""
        result = parse_query(f"{field}:{domain}")
        assert result.fts_query == f'{column}:"@example.com"'
        assert result.where_clauses == []

    def test_nul_separates_words(self):
        """SQLite ends the MATCH string at NUL, which would leave a quote open."""
        assert parse_query("invoice\0paid?").fts_query == 'invoice "paid?"'

    def test_prefix_matching(self):
        """Test prefix matching with * stays unquoted."""
        result = parse_query("meet*")
        assert result.error is None
        assert result.fts_query == "meet*"

    def test_prefix_matching_with_special_chars(self):
        """Test prefix with special chars gets prefix quoted."""
        result = parse_query("year-end*")
        assert result.error is None
        assert result.fts_query == '("year-end"* OR yearend*)'

    def test_negation(self):
        """Test negation becomes FTS NOT."""
        result = parse_query("invoice -spam")
        assert result.error is None
        assert result.fts_query == "invoice NOT spam"

    def test_negated_from_email_filter(self):
        """Test -from:email generates != WHERE clause."""
        result = parse_query("example -from:sender@example.com")
        assert result.error is None
        assert "example" in result.fts_query
        assert "e.sender_email != ?" in result.where_clauses
        assert "sender@example.com" in result.params

    def test_negated_from_name_filter(self):
        """Test -from:name generates FTS NOT."""
        result = parse_query("invoice -from:alice")
        assert result.error is None
        assert result.fts_query == "invoice NOT sender:alice"

    def test_negated_to_email_filter(self):
        """Test -to:email generates NOT_RECIPIENT_EMAIL marker."""
        result = parse_query("-to:bob@example.com")
        assert result.error is None
        assert "__NOT_RECIPIENT_EMAIL__" in result.where_clauses
        assert "bob@example.com" in result.params

    def test_negated_subject_filter(self):
        """Test -subject:word generates FTS NOT."""
        result = parse_query("invoice -subject:spam")
        assert result.error is None
        assert result.fts_query == "invoice NOT subject:spam"

    def test_negated_label_filter(self):
        """Test -label:name uses marker for indexed lookup."""
        result = parse_query("-label:spam")
        assert result.error is None
        assert "__NOT_LABEL__" in result.where_clauses
        assert "spam" in result.params  # Preserved as-is for case-insensitive SQL match

    def test_negated_has_attachment(self):
        """Test -has:attachment uses has_attachments column."""
        result = parse_query("-has:attachment")
        assert result.error is None
        assert "e.has_attachments = 0" in result.where_clauses

    def test_negated_phrase(self):
        """Test -"phrase" generates FTS NOT with quotes."""
        result = parse_query('invoice -"meeting notes"')
        assert result.error is None
        assert result.fts_query == 'invoice NOT "meeting notes"'

    def test_negated_empty_filter_error(self):
        """Test empty negated filter returns error."""
        result = parse_query("-from:")
        assert result.error is not None
        assert "Empty value" in result.error

    def test_or_operator(self):
        """Test OR operator."""
        result = parse_query("invoice OR receipt")
        assert result.error is None
        assert "OR" in result.fts_query

    @pytest.mark.parametrize(
        ("query", "term"),
        [
            ("label:A OR label:B", "label:A"),
            ("invoice OR label:A", "label:A"),
            ("invoice OR -label:A", "-label:A"),
            ("to:a@example.com OR to:b@example.com", "to:a@example.com"),
            ("from:a@example.com OR invoice", "from:a@example.com"),
            ("invoice OR before:2024-01-01", "before:2024-01-01"),
            ("role:sent OR invoice", "role:sent"),
            ("invoice OR is:active", "is:active"),
            ("has:attachment OR invoice", "has:attachment"),
            ("(invoice label:A) OR receipt", "label:A"),
            ("(label:A)", "label:A"),
        ],
    )
    def test_filter_with_or_or_parentheses_is_rejected(self, query, term):
        """SQL filters apply to the whole search, so they cannot be OR alternatives."""
        result = parse_query(query)
        assert result.error is not None
        assert f"'{term}'" in result.error

    @pytest.mark.parametrize(
        "query",
        [
            "(invoice OR receipt) label:A",
            "invoice OR receipt is:active",
            "from:alice OR subject:invoice",
            "invoice OR attachment:pdf",
        ],
    )
    def test_filter_outside_or_is_accepted(self, query):
        """Filters away from OR, and FTS-backed field terms beside it, still parse."""
        assert parse_query(query).error is None

    def test_combined_query(self):
        """Test query with filters and text."""
        result = parse_query("from:alice@test.com label:inbox invoice")
        assert result.error is None
        assert "e.sender_email = ?" in result.where_clauses
        assert "__LABEL__" in result.where_clauses
        assert result.fts_query == "invoice"

    def test_unclosed_quote_error(self):
        """Test unclosed quote returns error."""
        result = parse_query('"unclosed')
        assert result.error is not None
        assert "Unclosed quote" in result.error

    def test_or_at_end_error(self):
        """Test OR at end returns error."""
        result = parse_query("invoice OR")
        assert result.error is not None
        assert "end with OR" in result.error

    def test_empty_query(self):
        """Test empty query returns empty ParsedQuery."""
        result = parse_query("")
        assert result.error is None
        assert result.fts_query == ""
        assert not result.where_clauses

    def test_empty_filter_value_error(self):
        """Test empty filter value returns error."""
        result = parse_query("from:")
        assert result.error is not None
        assert "Empty value" in result.error

    def test_from_obrien_escaped(self):
        """Test special characters in values are escaped."""
        result = parse_query("from:o'brien")
        assert result.error is None
        # The apostrophe doesn't need FTS escaping, but @ would
        # Just verify no error
        assert "sender:" in result.fts_query

    def test_special_chars_in_search(self):
        """Test special characters in search terms are handled."""
        result = parse_query("c++ tutorial")
        assert result.error is None
        # ++ might need escaping but should not error

    def test_has_fts_method(self):
        """Test has_fts() method."""
        result = parse_query("invoice")
        assert result.has_fts() is True

        result2 = parse_query("from:alice@test.com")
        assert result2.has_fts() is False

    def test_has_error_method(self):
        """Test has_error() method."""
        result = parse_query("invoice")
        assert result.has_error() is False

        result2 = parse_query('"unclosed')
        assert result2.has_error() is True


class TestDateFilterTimezone:
    """Tests for timezone-aware before:/after: date filters."""

    def test_before_with_tz_converts_to_utc(self):
        """With timezone, before: converts local midnight to UTC."""
        tz = ZoneInfo("Asia/Seoul")  # UTC+9
        result = parse_query("before:2024-01-15", tz=tz)
        assert "e.email_date < ?" in result.where_clauses
        # 2024-01-15 00:00 KST = 2024-01-14 15:00 UTC
        assert result.params[0] == "2024-01-14T15:00:00"

    def test_after_with_tz_converts_to_utc(self):
        """With timezone, after: converts local midnight to UTC."""
        tz = ZoneInfo("America/New_York")  # UTC-5
        result = parse_query("after:2024-06-01", tz=tz)
        assert "e.email_date >= ?" in result.where_clauses
        # 2024-06-01 00:00 EDT (UTC-4 in summer) = 2024-06-01 04:00 UTC
        assert result.params[0] == "2024-06-01T04:00:00"


class TestNegatedFilters:
    """Tests for negated filters and phrases in the tokenizer."""

    def test_negated_phrase(self):
        """-"exact phrase" should become a NEGATION token."""
        tokens, error = _tokenize('-"exact phrase"')
        assert error is None
        assert tokens == [Token(TokenType.NEGATION, "exact phrase", quoted=True)]

    def test_negated_phrase_unclosed_quote(self):
        """An unclosed negated phrase should report the error."""
        _, error = _tokenize('-"unclosed')
        assert error is not None
        assert "Unclosed quote" in error

    def test_negated_filter(self):
        """-from:alice should produce a negated FILTER token."""
        tokens, error = _tokenize("-from:alice@example.com")
        assert error is None
        assert tokens == [Token(TokenType.FILTER, "alice@example.com", field="from", negated=True)]

    def test_negated_filter_aliases_are_normalized(self):
        """Negated field aliases should normalize like their positive forms."""
        for query, field in [
            ("-sender:alice", "from"),
            ("-recipients:bob", "to"),
            ("-tag:Work", "label"),
            ("-attachments:pdf", "attachment"),
        ]:
            tokens, error = _tokenize(query)
            assert error is None, query
            assert tokens[0].field == field, query
            assert tokens[0].negated is True, query

    def test_negated_filter_with_quoted_value(self):
        """A quoted negated filter value should be captured whole."""
        tokens, error = _tokenize('-label:"[Gmail]/All Mail"')
        assert error is None
        assert tokens == [Token(TokenType.FILTER, "[Gmail]/All Mail", field="label", negated=True)]

    def test_negated_filter_quoted_value_unclosed(self):
        """An unclosed quoted negated filter value should report the error."""
        _, error = _tokenize('-label:"[Gmail]/All Mail')
        assert error is not None
        assert "Unclosed quote" in error

    def test_negated_filter_empty_value(self):
        """A negated filter with no value should report the error."""
        _, error = _tokenize("-from:")
        assert error == "Empty value for '-from:' filter"

    def test_negated_unknown_field_is_a_plain_negation(self):
        """An unrecognized field should be treated as a negated word."""
        tokens, error = _tokenize("-nosuchfield:value")
        assert error is None
        assert tokens[0].type == TokenType.NEGATION

    def test_negated_word(self):
        """-word should become a NEGATION token."""
        tokens, error = _tokenize("-spam")
        assert error is None
        assert tokens == [Token(TokenType.NEGATION, "spam")]

    def test_bare_dash_is_a_word(self):
        """A lone '-' is not a negation and should be treated as a word."""
        tokens, error = _tokenize("- invoice")
        assert error is None
        assert tokens[-1] == Token(TokenType.WORD, "invoice")

    def test_positive_filter_quoted_value_unclosed(self):
        """An unclosed quoted filter value should report the error."""
        _, error = _tokenize('label:"[Gmail]/All Mail')
        assert error is not None
        assert "Unclosed quote" in error

    def test_positive_filter_empty_value(self):
        """A filter with no value should report the error."""
        _, error = _tokenize("subject:")
        assert error == "Empty value for 'subject:' filter"

    def test_long_unclosed_quote_is_truncated_in_error(self):
        """A long unclosed phrase should be elided in the error message."""
        _, error = _tokenize('"' + "x" * 60)
        assert error is not None
        assert "..." in error


class TestParseQueryNegation:
    """Tests for how parse_query renders negated filters into SQL/FTS."""

    def test_negated_from_address(self):
        """-from: with an address should produce an inequality clause."""
        result = parse_query("-from:alice@example.com")
        assert result.error is None
        assert any("!=" in c or "NOT" in c for c in result.where_clauses)

    def test_negated_subject_becomes_fts_not(self):
        """-subject: should render as an FTS NOT term."""
        result = parse_query("report -subject:invoice")
        assert result.error is None
        assert result.fts_query == "report NOT subject:invoice"

    def test_negated_label_uses_placeholder(self):
        """-label: should emit the negated-label placeholder clause."""
        result = parse_query("-label:Work")
        assert result.error is None
        assert "__NOT_LABEL__" in result.where_clauses
        assert "Work" in result.params

    def test_negated_attachment_becomes_fts_not(self):
        """-attachment: should render as an FTS NOT term."""
        result = parse_query("invoice -attachment:pdf")
        assert result.error is None
        assert result.fts_query == "invoice NOT attachments:pdf"

    def test_negated_has_attachment(self):
        """-has:attachment should select emails without attachments."""
        result = parse_query("-has:attachment")
        assert result.error is None
        assert "e.has_attachments = 0" in result.where_clauses

    def test_negated_before_inverts_comparison(self):
        """-before: should become a >= comparison."""
        result = parse_query("-before:2024-01-15")
        assert result.error is None
        assert "e.email_date >= ?" in result.where_clauses

    def test_negated_after_inverts_comparison(self):
        """-after: should become a < comparison."""
        result = parse_query("-after:2024-01-15")
        assert result.error is None
        assert "e.email_date < ?" in result.where_clauses

    def test_invalid_before_date(self):
        """An unparseable before: date should be an error."""
        result = parse_query("before:not-a-date")
        assert result.error is not None
        assert "Invalid date format for 'before:'" in result.error

    def test_invalid_after_date(self):
        """An unparseable after: date should be an error."""
        result = parse_query("after:2024-13-45")
        assert result.error is not None
        assert "Invalid date format for 'after:'" in result.error

    @pytest.mark.parametrize("term", ["before:16/04/2004", "-before:2024", "after:2024-02-30", "-after:7d"])
    def test_every_rejected_date_names_accepted_formats(self, term):
        error = parse_query(term).error
        examples = re.findall(r"\d{4}-\d{2}-\d{2}|\d{2}/\d{2}/\d{4}", error.partition(". ")[2])
        assert len(examples) == 2
        assert {_normalize_date(example) for example in examples} == {"2024-01-31"}

    @pytest.mark.parametrize("field", ["before", "after", "-before", "-after"])
    def test_every_date_filter_accepts_each_spelling(self, field):
        expected = parse_query(f"{field}:2004-04-06", tz=ZoneInfo("Asia/Seoul"))
        assert expected.params == ["2004-04-05T15:00:00"]
        for text in ("2004/4/6", "2004-4-6", "04/06/2004"):
            assert parse_query(f"{field}:{text}", tz=ZoneInfo("Asia/Seoul")) == expected


class TestNormalizeDateBounds:
    """Tests for _normalize_date range validation."""

    def test_valid_date(self):
        """A well-formed date should normalize unchanged."""
        assert _normalize_date("2024-01-15") == "2024-01-15"

    def test_month_zero_rejected(self):
        """Month 0 is out of range."""
        assert _normalize_date("2024-00-15") is None

    def test_month_thirteen_rejected(self):
        """Month 13 is out of range."""
        assert _normalize_date("2024-13-15") is None

    def test_day_zero_rejected(self):
        """Day 0 is out of range."""
        assert _normalize_date("2024-01-00") is None

    def test_day_thirtytwo_rejected(self):
        """Day 32 is out of range."""
        assert _normalize_date("2024-01-32") is None

    def test_garbage_rejected(self):
        """A non-date string should be rejected."""
        assert _normalize_date("yesterday") is None


class TestDateToUtcIso:
    """Tests for _date_to_utc_iso timezone conversion."""

    def test_converts_local_midnight_to_utc(self):
        """Midnight in a +09:00 zone is 15:00 UTC the previous day."""
        from ownmail.query import _date_to_utc_iso

        result = _date_to_utc_iso("2024-01-15", ZoneInfo("Asia/Seoul"))
        assert result == "2024-01-14T15:00:00"

    def test_malformed_date_falls_back_to_input(self):
        """An unparseable date should be returned as-is rather than raising."""
        from ownmail.query import _date_to_utc_iso

        assert _date_to_utc_iso("not-a-date", ZoneInfo("UTC")) == "not-a-date"


class TestTokenizerStructure:
    """Tests for parentheses, OR handling and validation."""

    def test_parentheses_become_tokens(self):
        """Parentheses should be emitted as grouping tokens."""
        tokens, error = _tokenize("(a OR b)")
        assert error is None
        assert tokens[0] == Token(TokenType.LPAREN, "(")
        assert tokens[-1] == Token(TokenType.RPAREN, ")")

    def test_or_is_case_insensitive(self):
        """'or' in any case should be the OR operator."""
        for word in ("OR", "or", "Or"):
            tokens, error = _tokenize(f"a {word} b")
            assert error is None, word
            assert tokens[1].type == TokenType.OR, word

    def test_leading_or_is_rejected(self):
        """A query starting with OR is malformed."""
        assert _validate_tokens([Token(TokenType.OR, "OR")]) == "Search cannot start with OR"

    def test_empty_token_list_is_valid(self):
        """No tokens is not an error."""
        assert _validate_tokens([]) is None

    def test_quoted_phrase_with_parens_inside(self):
        """Parentheses inside a quoted phrase should stay part of the phrase."""
        tokens, error = _tokenize('"a (b) c"')
        assert error is None
        assert tokens == [Token(TokenType.PHRASE, "a (b) c")]

    def test_word_stops_at_paren(self):
        """A word abutting a paren should be split from it."""
        tokens, error = _tokenize("invoice)")
        assert error is None
        assert tokens[0] == Token(TokenType.WORD, "invoice")
        assert tokens[1] == Token(TokenType.RPAREN, ")")

    def test_whitespace_only_query(self):
        """A blank query should produce no tokens."""
        tokens, error = _tokenize("   ")
        assert error is None
        assert tokens == []

    def test_long_unclosed_negated_quote_is_truncated(self):
        """A long unclosed negated phrase should be elided in the error."""
        _, error = _tokenize('-"' + "x" * 60)
        assert error is not None
        assert "..." in error

    def test_long_unclosed_filter_quote_is_truncated(self):
        """A long unclosed quoted filter value should be elided."""
        _, error = _tokenize('label:"' + "x" * 60)
        assert error is not None
        assert "..." in error


class TestGmailOperators:
    """Gmail operators that ownmail lacks are errors; other text with a colon is searched."""

    @pytest.mark.parametrize(
        "query,equivalent",
        [
            ("in:sent", "'role:sent'"),
            ("-in:sent", "'-role:sent'"),
            ("IN:Sent", "'role:sent'"),
            ("in:draft", "'role:drafts'"),
            ("in:drafts", "'role:drafts'"),
            ("in:spam", "'role:spam'"),
            ("in:trash", "'role:trash'"),
            ("is:sent", "'role:sent'"),
            ("in:inbox", "'is:active'"),
            ("in:archive", "'is:archived'"),
            ("in:Work", "'label:Work'"),
            ('in:"My Mail"', "'label:\"My Mail\"'"),
            ("in:anywhere", "every folder"),
            ("category:primary", "'label:CATEGORY_PERSONAL'"),
            ("category:promotions", "'label:CATEGORY_PROMOTIONS'"),
            ("cc:bob@example.com", "'to:bob@example.com'"),
            ("-bcc:bob", "'-to:bob'"),
            ('cc:"Bob Lee"', "'to:\"Bob Lee\"'"),
            ("deliveredto:bob@example.com", "'to:bob@example.com'"),
            ("list:info@example.com", "'to:info@example.com'"),
            ("older:2024/01/02", "'before:2024/01/02'"),
            ("newer:2024/01/02", "'after:2024/01/02'"),
            ("older_than:1y", "'before:2024-01-31'"),
            ("newer_than:7d", "'after:2024-01-31'"),
            ("has:drive", "'has:attachment'"),
            ("invoice has:youtube", "'has:attachment'"),
        ],
    )
    def test_error_names_the_operator_and_its_equivalent(self, query, equivalent):
        error = parse_query(query).error
        operator = query.removeprefix("invoice ").split(":")[0].lower()
        assert f"does not support '{operator}:" in error
        assert equivalent in error

        suggestion = equivalent.strip("'")
        if ":" in suggestion:
            assert parse_query(suggestion).error is None

    @pytest.mark.parametrize(
        "query",
        [
            "larger:5M",
            "smaller:5M",
            "size:1000",
            "rfc822msgid:a@example.com",
            "in:snoozed",
            "is:unread",
            "is:starred",
            "category:reservations",
            "in:",
            "-size:",
        ],
    )
    def test_operator_without_an_equivalent_suggests_only_quoting(self, query):
        assert parse_query(query).error == (
            f"ownmail does not support '{query}'. To search for the text itself, put it in quotes."
        )

    @pytest.mark.parametrize("query", ["cc:", "cc: bob", "-cc:"])
    def test_empty_operator_names_the_equivalent(self, query):
        assert "Use 'to:'," in parse_query(query).error

    @pytest.mark.parametrize("text", ["in:sent", "newer_than:7d", "is:unread"])
    def test_quoted_operator_is_searched_as_text(self, text):
        assert parse_query(f'"{text}"') == ParsedQuery(fts_query=f'"{text}"')
        negated = parse_query(f'-"{text}"')
        assert negated.error is None and negated.params == [f'"{text}"']

    @pytest.mark.parametrize("text", ["https://example.com/in:sent", "12:30", "re:invoice", "within:sent", ":in"])
    def test_other_text_with_a_colon_is_searched(self, text):
        assert parse_query(text) == ParsedQuery(fts_query=f'"{text}"')

    def test_has_value_is_case_insensitive(self):
        assert parse_query("has:Attachment").where_clauses == ["e.has_attachments = 1"]

    @pytest.mark.parametrize("field,comparison", [("before", "<"), ("after", ">=")])
    def test_date_filters_accept_slashes(self, field, comparison):
        parsed = parse_query(f"{field}:2024/01/02", tz=ZoneInfo("UTC"))
        assert parsed == ParsedQuery(where_clauses=[f"e.email_date {comparison} ?"], params=["2024-01-02T00:00:00"])
