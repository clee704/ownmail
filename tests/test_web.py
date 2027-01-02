"""Tests for web interface."""

import email
import sqlite3
from html import escape as html_escape
from unittest.mock import MagicMock
from urllib.parse import urlsplit

import pytest
from lxml import html

from ownmail.config import resolve_timezone
from ownmail.message_content import _format_size
from ownmail.web import (
    IMAGE_BLOCKING_CSP,
    MESSAGE_CSP,
    _extract_body_content,
    _extract_snippet,
    _format_date_long,
    _format_date_short,
    _get_server_timezone_name,
    _to_local_datetime,
    create_app,
    decode_header,
    parse_email_address,
    parse_recipients,
)
from tests.conftest import create_test_app, message_content, mock_archive_db


class TestDecodeHeader:
    """Tests for decode_header function."""

    def test_plain_text(self):
        """Plain text should pass through unchanged."""
        assert decode_header("Hello World") == "Hello World"

    def test_empty_string(self):
        """Empty string should return empty."""
        assert decode_header("") == ""

    def test_none(self):
        """None should return empty string."""
        assert decode_header(None) == ""

    def test_utf8_base64(self):
        """UTF-8 Base64 encoded header should be decoded."""
        # "테스트" in Korean, Base64 encoded
        encoded = "=?UTF-8?B?7YWM7Iqk7Yq4?="
        result = decode_header(encoded)
        assert result == "테스트"

    def test_utf8_quoted_printable(self):
        """UTF-8 quoted-printable encoded header should be decoded."""
        encoded = "=?UTF-8?Q?Hello_World?="
        result = decode_header(encoded)
        assert result == "Hello World"

    def test_mixed_encoded_plain(self):
        """Mixed encoded and plain text should be decoded."""
        encoded = "=?UTF-8?B?7YWM7Iqk7Yq4?= Test"
        result = decode_header(encoded)
        assert "테스트" in result
        assert "Test" in result

    def test_split_multibyte_encoded_words(self):
        """Split multi-byte chars across encoded-words should be decoded."""
        # This is a malformed header where a multi-byte char is split
        # "PhpBB2 forum at ROPAS에 오신것을 환영합니다" split across two encoded-words
        encoded = "=?utf-8?B?UGhwQkIyIGZvcnVtIGF0IFJPUEFT7JeQIOyYpOyLoOqyg+ydhCDtmZjsmIHtla?= =?utf-8?B?nri4jri6Q=?="
        result = decode_header(encoded)
        # Should decode to readable Korean, not return the raw encoded string
        assert "=?" not in result
        assert "ROPAS" in result

    def test_malformed_base64_fallback(self):
        """Malformed base64 should not crash, return best effort."""
        # Invalid base64 that can't be decoded
        encoded = "=?utf-8?B?invalid!!!base64?="
        result = decode_header(encoded)
        # Should return something, not crash
        assert isinstance(result, str)


class TestParseEmailAddress:
    """Tests for parse_email_address function."""

    def test_name_and_email(self):
        """Parse name and email address."""
        name, email_addr = parse_email_address("John Doe <john@example.com>")
        assert name == "John Doe"
        assert email_addr == "john@example.com"

    def test_email_only(self):
        """Parse email-only address."""
        name, email_addr = parse_email_address("john@example.com")
        assert name == ""
        assert email_addr == "john@example.com"

    def test_quoted_name(self):
        """Parse quoted name."""
        name, email_addr = parse_email_address('"Doe, John" <john@example.com>')
        assert name == "Doe, John"  # Quotes are stripped
        assert email_addr == "john@example.com"

    def test_empty(self):
        """Empty string should return empty tuple."""
        name, email_addr = parse_email_address("")
        assert name == ""
        assert email_addr == ""


class TestParseRecipients:
    """Tests for parse_recipients function."""

    def test_single_recipient(self):
        """Parse single recipient."""
        result = parse_recipients("john@example.com")
        assert len(result) == 1
        assert result[0]["email"] == "john@example.com"

    def test_multiple_recipients(self):
        """Parse multiple comma-separated recipients."""
        result = parse_recipients("john@example.com, jane@example.com")
        assert len(result) == 2
        assert result[0]["email"] == "john@example.com"
        assert result[1]["email"] == "jane@example.com"

    def test_recipients_with_names(self):
        """Parse recipients with names."""
        result = parse_recipients("John <john@example.com>, Jane <jane@example.com>")
        assert len(result) == 2
        assert result[0]["name"] == "John"
        assert result[0]["email"] == "john@example.com"


class TestExtractSnippet:
    """Tests for _extract_snippet function."""

    def test_plain_text_email(self):
        """Extract snippet from plain text email."""
        msg = email.message_from_string("Content-Type: text/plain\n\nHello, this is a test email body.")
        snippet = _extract_snippet(msg)
        assert "Hello" in snippet
        assert "test email" in snippet

    def test_long_text_truncation(self):
        """Long text should be truncated."""
        long_text = "A" * 200
        msg = email.message_from_string(f"Content-Type: text/plain\n\n{long_text}")
        snippet = _extract_snippet(msg, max_len=50)
        assert len(snippet) <= 54  # 50 + "..."
        assert snippet.endswith("...")


class TestFormatSize:
    """Tests for _format_size function."""

    def test_bytes(self):
        """Small sizes should be in bytes."""
        assert _format_size(500) == "500 B"

    def test_kilobytes(self):
        """Medium sizes should be in KB."""
        assert _format_size(2048) == "2.0 KB"

    def test_megabytes(self):
        """Large sizes should be in MB."""
        assert _format_size(2 * 1024 * 1024) == "2.0 MB"


class TestCreateApp:
    """Tests for Flask app creation and routes."""

    @pytest.fixture
    def mock_archive(self, tmp_path):
        """Create a mock archive for testing."""
        archive = MagicMock()
        archive.archive_dir = tmp_path
        archive.db = mock_archive_db()
        archive.db.get_stats.return_value = {
            "total_emails": 100,
            "indexed_emails": 100,
        }
        archive.search.return_value = []
        return archive

    def test_app_creation(self, mock_archive):
        """App should be created successfully."""
        app = create_test_app(mock_archive)
        assert app is not None

    def test_index_route(self, mock_archive):
        """Index route should redirect to search."""
        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.get("/")
            assert response.status_code == 302
            assert response.location == "/search"

    def test_search_route_empty(self, mock_archive):
        """Search route with no query should return search page."""
        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.get("/search")
            assert response.status_code == 200

    def test_search_route_with_query(self, mock_archive):
        """Search route with query should call archive.search."""
        mock_archive.search.return_value = []
        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.get("/search?q=test")
            assert response.status_code == 200
            mock_archive.search.assert_called()

    def test_search_error_handling(self, mock_archive):
        """Search errors should be handled gracefully."""
        mock_archive.search.side_effect = Exception("FTS syntax error")
        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.get("/search?q=tpc-ds")
            assert response.status_code == 200
            assert b"error" in response.data.lower()

    def test_unsupported_operator_is_explained(self, mock_archive):
        """An operator that ownmail lacks should show its equivalent."""
        app = create_test_app(mock_archive)
        with app.test_client() as client:
            page = html.fromstring(client.get("/search?q=in:sent").data)
        [alert] = page.xpath('//*[@role="alert"]')
        assert "ownmail does not support 'in:sent'. Use 'role:sent'." in alert.text_content()
        mock_archive.search.assert_not_called()

    def test_help_route(self, mock_archive):
        """Help route should return help page."""
        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.get("/help")
            assert response.status_code == 200
            assert b"Search syntax" in response.data
            document = html.fromstring(response.data)
            queries = document.xpath("//table//code/text()")
            assert "attachment:pdf (report OR invoice)" in queries
            assert "apple -orange" in queries
            assert 'apple -"exact phrase"' in queries
            assert "(apple OR orange)" in queries
            assert "attachment:pdf report OR invoice" not in queries
            assert "urgent (report OR notice)" in queries
            assert "-orange" in queries
            text = " ".join(document.text_content().split())
            assert "implicit AND, which binds more tightly than OR" in text
            assert "Urgent emails on or after January 1, 2024" in text
            assert "Urgent emails this year" not in text

    def test_email_route_not_found(self, mock_archive):
        """Email route with invalid ID should return 404."""
        mock_archive.db.get_email_by_id.return_value = None
        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.get("/email/nonexistent")
            assert response.status_code == 404

    def test_trusted_senders_config(self, mock_archive):
        """Trusted senders should be configured."""
        app = create_test_app(
            mock_archive,
            trusted_senders=["trusted@example.com"],
        )
        assert "trusted@example.com" in app.config["trusted_senders"]

    def test_trust_sender_route(self, mock_archive, tmp_path):
        """Trust sender route should add to trusted set."""
        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.post(
                "/trust-sender",
                data={"email": "new@example.com", "redirect": "/"},
                follow_redirects=False,
            )
            assert response.status_code == 302
            assert "new@example.com" in app.config["trusted_senders"]

    def test_untrust_sender_route(self, mock_archive):
        """Untrust sender route should remove from trusted set."""
        app = create_test_app(mock_archive, trusted_senders=["trusted@example.com"])
        with app.test_client() as client:
            response = client.post(
                "/untrust-sender",
                data={"email": "trusted@example.com"},
            )
            assert response.status_code == 200
            assert "trusted@example.com" not in app.config["trusted_senders"]

    def test_untrust_sender_empty_email(self, mock_archive):
        """Untrust sender with empty email should return error."""
        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.post(
                "/untrust-sender",
                data={"email": ""},
            )
            assert response.status_code == 200
            assert b"error" in response.data

    def test_search_with_pagination(self, mock_archive):
        """Search with pagination should work."""
        # Return more than one page of results
        mock_archive.search.return_value = [
            (f"msg{i}", f"file{i}.eml", f"Subject {i}", "sender@example.com", "2024-01-01", "snippet", 0)
            for i in range(25)  # More than default page size
        ]
        app = create_test_app(mock_archive, page_size=20)
        with app.test_client() as client:
            response = client.get("/search?q=test&page=1")
            assert response.status_code == 200
            assert b"ownmail-toolbar-arrow" in response.data  # Has pagination

    def test_search_sort_options(self, mock_archive):
        """Search with different sort options should work."""
        mock_archive.search.return_value = []
        app = create_test_app(mock_archive)
        with app.test_client() as client:
            # Date desc sort
            response = client.get("/search?q=test&sort=date_desc")
            assert response.status_code == 200

            # Date asc sort
            response = client.get("/search?q=test&sort=date_asc")
            assert response.status_code == 200

            # Invalid sort should default to newest first
            response = client.get("/search?q=test&sort=invalid")
            assert response.status_code == 200

    def test_verbose_mode(self, mock_archive, capsys):
        """Verbose mode should print timing info."""
        app = create_test_app(mock_archive, verbose=True)
        with app.test_client() as client:
            response = client.get("/search")
            assert response.status_code == 200
            # Verbose logging happens via print


class TestDecodeTextBody:
    """Tests for _decode_text_body function."""

    def test_utf8_content(self):
        """UTF-8 content should decode correctly."""
        from ownmail.web import _decode_text_body

        payload = b"Hello World"
        result = _decode_text_body(payload, "utf-8")
        assert result == "Hello World"

    def test_korean_content_euc_kr(self):
        """Korean EUC-KR content should decode correctly."""
        from ownmail.web import _decode_text_body

        payload = "안녕하세요".encode("euc-kr")
        result = _decode_text_body(payload, "euc-kr")
        assert "안녕하세요" in result

    def test_no_charset_auto_detect(self):
        """Content without charset should auto-detect."""
        from ownmail.web import _decode_text_body

        payload = b"Hello World"
        result = _decode_text_body(payload, None)
        assert "Hello" in result

    def test_invalid_charset_fallback(self):
        """Invalid charset should fallback to auto-detection."""
        from ownmail.web import _decode_text_body

        payload = b"Hello World"
        result = _decode_text_body(payload, "invalid-charset-xyz")
        assert "Hello" in result

    def test_charset_alias_is_mapped(self):
        """ks_c_5601-1987 should be treated as cp949."""
        from ownmail.web import _decode_text_body

        assert _decode_text_body("안녕하세요".encode("cp949"), "ks_c_5601-1987") == "안녕하세요"

    def test_wrong_declared_charset_falls_through_to_detection(self):
        """A wrong declared charset should not corrupt the output."""
        from ownmail.web import _decode_text_body

        assert _decode_text_body("안녕하세요 반갑습니다".encode(), "euc-kr") == "안녕하세요 반갑습니다"

    def test_undeclared_cjk_is_detected(self):
        """CJK bytes with no declared charset should still decode."""
        from ownmail.web import _decode_text_body

        payload = ("안녕하세요 반갑습니다 " * 5).encode("euc-kr")
        assert "안녕하세요" in _decode_text_body(payload, None)

    def test_undecodable_bytes_degrade(self):
        """Bytes nothing decodes cleanly should still return a string."""
        from ownmail.web import _decode_text_body

        assert isinstance(_decode_text_body(bytes(range(0x80, 0x100)), None), str)


class TestDecodeHtmlBody:
    """Tests for _decode_html_body function."""

    def test_utf8_preview_padding_preserves_punctuation(self):
        from ownmail.message_content import _decode_html_body

        padding = "\u2007\u034f" * 400
        body = f'<div style="display:none">{padding}</div><p>• Café — update</p>'

        assert _decode_html_body(body.encode("utf-8"), "utf-8") == body

    def test_html_with_meta_charset(self):
        """HTML with meta charset should use it."""
        from ownmail.message_content import _decode_html_body

        html = b'<html><head><meta charset="utf-8"></head><body>Hello</body></html>'
        result = _decode_html_body(html, None)
        assert "Hello" in result

    def test_html_with_header_charset(self):
        """HTML with header charset should use it."""
        from ownmail.message_content import _decode_html_body

        html = "Hello 안녕".encode()
        result = _decode_html_body(html, "utf-8")
        assert "Hello" in result

    def test_html_no_charset_fallback(self):
        """HTML without charset should fallback."""
        from ownmail.message_content import _decode_html_body

        html = b"<html><body>Hello World</body></html>"
        result = _decode_html_body(html, None)
        assert "Hello" in result

    def test_wrong_declared_charset_falls_back_to_meta(self):
        """A bad header charset should not prevent meta-tag detection."""
        from ownmail.message_content import _decode_html_body

        html = '<html><head><meta charset="euc-kr"></head><body>안녕하세요 반갑습니다</body></html>'
        assert "안녕하세요" in _decode_html_body(html.encode("euc-kr"), "utf-8")

    def test_undeclared_cjk_is_detected(self):
        """CJK HTML with no charset anywhere should still decode."""
        from ownmail.message_content import _decode_html_body

        payload = ("<p>안녕하세요 반갑습니다</p>" * 5).encode("euc-kr")
        assert "안녕하세요" in _decode_html_body(payload, None)

    def test_unknown_charset_name_falls_back(self):
        """An unrecognized charset name should not raise."""
        from ownmail.message_content import _decode_html_body

        assert _decode_html_body(b"<p>Hello</p>", "not-a-real-charset") == "<p>Hello</p>"


class TestRawEmailRoute:
    """Tests for /raw/<email_id> route."""

    def test_raw_email_found(self, tmp_path):
        """Raw email route should return file content."""
        from unittest.mock import MagicMock

        from tests.conftest import create_test_app

        # Create test .eml file
        eml_content = b"From: test@example.com\nSubject: Test\n\nBody"
        eml_path = tmp_path / "emails" / "test.eml"
        eml_path.parent.mkdir(parents=True)
        eml_path.write_bytes(eml_content)

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_by_id.return_value = ("msg1", "emails/test.eml", None, None, None, None)
        mock_archive.db.get_email_count.return_value = 100

        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.get("/raw/msg1")
            assert response.status_code == 200
            assert b"From: test@example.com" in response.data

    def test_raw_email_not_found(self, tmp_path):
        """Raw email route should 404 for missing email."""
        from unittest.mock import MagicMock

        from tests.conftest import create_test_app

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_by_id.return_value = None
        mock_archive.db.get_email_count.return_value = 100

        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.get("/raw/nonexistent")
            assert response.status_code == 404


class TestAttachmentRoute:
    """Tests for /attachment/<email_id>/<index> route."""

    def test_attachment_not_found(self, tmp_path):
        """Attachment route should 404 for missing email."""
        from unittest.mock import MagicMock

        from tests.conftest import create_test_app

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_by_id.return_value = None
        mock_archive.db.get_email_count.return_value = 100

        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.get("/attachment/msg1/0")
            assert response.status_code == 404

    def test_attachment_file_missing(self, tmp_path):
        """Attachment route should 404 for missing file."""
        from unittest.mock import MagicMock

        from tests.conftest import create_test_app

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_by_id.return_value = ("msg1", "missing.eml", None, None, None, None)
        mock_archive.db.get_email_count.return_value = 100

        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.get("/attachment/msg1/0")
            assert response.status_code == 404


class TestAttachmentDisposition:
    """Tests for inline preview vs download on the attachment route."""

    def _client(self, tmp_path, part_headers: bytes, payload: bytes = b"data"):
        from unittest.mock import MagicMock

        from tests.conftest import create_test_app

        raw = (
            b"From: a@b.com\r\nSubject: t\r\n"
            b'Content-Type: multipart/mixed; boundary="b1"\r\n\r\n--b1\r\n'
            + part_headers
            + b"\r\n\r\n"
            + payload
            + b"\r\n--b1--\r\n"
        )
        (tmp_path / "m.eml").write_bytes(raw)
        archive = MagicMock()
        archive.archive_dir = tmp_path
        archive.db = mock_archive_db(get_email_by_id=("msg1", "m.eml", None, None, None, None))
        return create_test_app(archive).test_client()

    @pytest.mark.parametrize(
        "part_headers",
        [
            b'Content-Type: application/pdf\r\nContent-Disposition: attachment; filename="a.pdf"',
            b'Content-Type: application/pdf\r\nContent-Disposition: inline; filename="a.pdf"',
            b'Content-Type: application/pdf; name="a.pdf"',
        ],
        ids=["attachment", "inline", "content-type-name"],
    )
    def test_pdf_is_served_inline_and_sandboxed(self, tmp_path, part_headers):
        """A safelisted type renders in the browser, boxed in by headers."""
        client = self._client(
            tmp_path,
            part_headers + b"\r\nContent-Transfer-Encoding: base64",
            payload=b"JVBERi0xLjQKAAEC/w==",
        )
        r = client.get("/attachment/msg1/0")
        assert r.status_code == 200
        assert r.data == b"%PDF-1.4\n\x00\x01\x02\xff"
        assert r.headers["Content-Type"] == "application/pdf"
        assert r.headers["Content-Disposition"].startswith("inline")
        assert r.headers["Content-Security-Policy"] == "default-src 'none'; sandbox; frame-ancestors 'self'"
        assert r.headers["X-Content-Type-Options"] == "nosniff"

    def test_svg_is_never_inline(self, tmp_path):
        """SVG can carry script, so it downloads however it is labelled."""
        client = self._client(
            tmp_path,
            b'Content-Type: image/svg+xml\r\nContent-Disposition: attachment; filename="a.svg"',
        )
        r = client.get("/attachment/msg1/0")
        assert r.headers["Content-Disposition"].startswith("attachment")
        assert r.headers["Content-Type"] == "application/octet-stream"
        assert r.headers["Content-Security-Policy"] == "script-src 'self'; frame-ancestors 'self'"

    def test_html_attachment_is_never_inline(self, tmp_path):
        """An HTML attachment must not render on the archive's origin."""
        client = self._client(
            tmp_path,
            b'Content-Type: text/html\r\nContent-Disposition: attachment; filename="a.html"',
            payload=b"<script>alert(1)</script>",
        )
        r = client.get("/attachment/msg1/0")
        assert r.headers["Content-Disposition"].startswith("attachment")
        assert r.headers["Content-Type"] == "application/octet-stream"

    @pytest.mark.parametrize(
        "part_headers",
        [
            b'Content-Type: application/pdf\r\nContent-Disposition: attachment; filename="a.pdf"',
            b'Content-Type: application/pdf\r\nContent-Disposition: inline; filename="a.pdf"',
            b'Content-Type: application/pdf; name="a.pdf"',
        ],
        ids=["attachment", "inline", "content-type-name"],
    )
    def test_download_query_forces_attachment(self, tmp_path, part_headers):
        """?download saves a previewable type instead of rendering it."""
        client = self._client(
            tmp_path,
            part_headers + b"\r\nContent-Transfer-Encoding: base64",
            payload=b"JVBERi0xLjQKAAEC/w==",
        )
        r = client.get("/attachment/msg1/0?download")
        assert r.status_code == 200
        assert r.data == b"%PDF-1.4\n\x00\x01\x02\xff"
        assert r.headers["Content-Disposition"].startswith("attachment")
        assert r.headers["Content-Type"] == "application/octet-stream"
        assert r.headers["Content-Security-Policy"] == "script-src 'self'; frame-ancestors 'self'"

    def test_text_keeps_a_declared_charset(self, tmp_path):
        """A charset codecs recognizes is passed through, exactly once."""
        client = self._client(
            tmp_path,
            b'Content-Type: text/plain; charset="euc-kr"\r\nContent-Disposition: attachment; filename="a.txt"',
        )
        r = client.get("/attachment/msg1/0")
        assert r.headers["Content-Type"] == "text/plain; charset=euc-kr"

    def test_text_falls_back_on_a_bogus_charset(self, tmp_path):
        """An unusable charset must not reach the header."""
        client = self._client(
            tmp_path,
            b'Content-Type: text/plain; charset="nonsuch-9000"\r\nContent-Disposition: attachment; filename="a.txt"',
        )
        r = client.get("/attachment/msg1/0")
        assert r.headers["Content-Type"] == "text/plain; charset=utf-8"

    def test_named_url_serves_the_attachment(self, tmp_path):
        """The name may trail the URL so a preview tab is titled with it."""
        client = self._client(
            tmp_path,
            b'Content-Type: image/png\r\nContent-Disposition: attachment; filename="a.png"',
        )
        r = client.get("/attachment/msg1/0/a.png")
        assert r.status_code == 200
        assert r.headers["Content-Type"] == "image/png"

    def test_trailing_name_is_decorative(self, tmp_path):
        """The index selects the part; a wrong trailing name changes nothing."""
        client = self._client(
            tmp_path,
            b'Content-Type: image/png\r\nContent-Disposition: attachment; filename="a.png"',
        )
        named = client.get("/attachment/msg1/0/not-the-real-name.zip")
        bare = client.get("/attachment/msg1/0")
        assert named.status_code == 200
        assert named.headers["Content-Type"] == "image/png"
        assert named.data == bare.data

    def test_charset_cannot_inject_a_header(self, tmp_path):
        """A charset carrying its own parameters is rejected outright."""
        client = self._client(
            tmp_path,
            b'Content-Type: text/plain; charset="utf-8; x=y"\r\nContent-Disposition: attachment; filename="a.txt"',
        )
        r = client.get("/attachment/msg1/0")
        assert r.headers["Content-Type"] == "text/plain; charset=utf-8"


class TestExtractSnippetMultipart:
    """Tests for _extract_snippet with multipart emails."""

    def test_multipart_email_snippet(self):
        """Extract snippet from multipart email."""
        import email

        from ownmail.web import _extract_snippet

        content = b"""MIME-Version: 1.0
Content-Type: multipart/alternative; boundary="boundary"

--boundary
Content-Type: text/plain

This is plain text content.
--boundary
Content-Type: text/html

<html><body>This is HTML</body></html>
--boundary--
"""
        msg = email.message_from_bytes(content)
        snippet = _extract_snippet(msg)
        assert "plain text" in snippet.lower()

    def test_html_only_message_yields_nothing(self):
        """A message with no text/plain part should produce no snippet."""
        raw = "Content-Type: text/html\n\n<p>only html</p>"
        assert _extract_snippet(email.message_from_string(raw)) == ""

    def test_empty_payload_yields_nothing(self):
        """An empty body should produce an empty snippet."""
        assert _extract_snippet(email.message_from_string("Content-Type: text/plain\n\n")) == ""


class TestViewEmailRoute:
    """Tests for /email/<email_id> route."""

    def test_view_email_success(self, tmp_path):
        """View email should render email detail page."""
        from unittest.mock import MagicMock

        from tests.conftest import create_test_app

        # Create test .eml file
        eml_content = b"""From: sender@example.com
To: recipient@example.com
Subject: Test Subject
Date: Mon, 15 Jan 2024 10:30:00 +0000
Content-Type: text/plain

This is the email body.
"""
        eml_path = tmp_path / "emails" / "test.eml"
        eml_path.parent.mkdir(parents=True)
        eml_path.write_bytes(eml_content)

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_by_id.return_value = ("msg1", "emails/test.eml", None, None, None, None)
        mock_archive.db.get_email_count.return_value = 100

        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.get("/email/msg1")
            assert response.status_code == 200
            assert b"Test Subject" in response.data
            assert b"sender@example.com" in response.data

    def test_view_email_with_html_body(self, tmp_path):
        """View email with HTML body should render HTML."""
        from unittest.mock import MagicMock

        from tests.conftest import create_test_app

        eml_content = b"""From: sender@example.com
To: recipient@example.com
Subject: HTML Email
Content-Type: text/html

<html><body><h1>HTML Title</h1><p>Paragraph text.</p></body></html>
"""
        eml_path = tmp_path / "emails" / "html.eml"
        eml_path.parent.mkdir(parents=True)
        eml_path.write_bytes(eml_content)

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_by_id.return_value = ("msg2", "emails/html.eml", None, None, None, None)
        mock_archive.db.get_email_count.return_value = 100

        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.get("/email/msg2")
            assert response.status_code == 200

    def test_view_email_with_attachment(self, tmp_path):
        """View email with attachment should show attachment info."""
        from unittest.mock import MagicMock

        from tests.conftest import create_test_app

        eml_content = b"""From: sender@example.com
To: recipient@example.com
Subject: With Attachment
MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="---=_Part"

-----=_Part
Content-Type: text/plain

Body text here.
-----=_Part
Content-Type: application/pdf
Content-Disposition: attachment; filename="document.pdf"

PDF content here
-----=_Part--
"""
        eml_path = tmp_path / "emails" / "attach.eml"
        eml_path.parent.mkdir(parents=True)
        eml_path.write_bytes(eml_content)

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_by_id.return_value = ("msg3", "emails/attach.eml", None, None, None, None)
        mock_archive.db.get_email_count.return_value = 100

        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.get("/email/msg3")
            assert response.status_code == 200
            assert b"document.pdf" in response.data

    def test_view_email_file_missing(self, tmp_path):
        """View email with missing file should 404."""
        from unittest.mock import MagicMock

        from tests.conftest import create_test_app

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_by_id.return_value = ("msg1", "emails/missing.eml", None, None, None, None)
        mock_archive.db.get_email_count.return_value = 100

        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.get("/email/msg1")
            assert response.status_code == 404

    def test_view_email_multipart_alternative(self, tmp_path):
        """View multipart/alternative email should prefer HTML."""
        from unittest.mock import MagicMock

        from tests.conftest import create_test_app

        eml_content = b"""From: sender@example.com
To: recipient@example.com
Subject: Multipart Alternative
MIME-Version: 1.0
Content-Type: multipart/alternative; boundary="---=_Part"

-----=_Part
Content-Type: text/plain

Plain text version.
-----=_Part
Content-Type: text/html

<html><body>HTML version</body></html>
-----=_Part--
"""
        eml_path = tmp_path / "emails" / "multipart.eml"
        eml_path.parent.mkdir(parents=True)
        eml_path.write_bytes(eml_content)

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_by_id.return_value = ("msg4", "emails/multipart.eml", None, None, None, None)
        mock_archive.db.get_email_count.return_value = 100

        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.get("/email/msg4")
            assert response.status_code == 200


class TestDownloadAttachment:
    """Tests for /attachment/<email_id>/<index> route."""

    def test_download_attachment_success(self, tmp_path):
        """Downloading attachment should return file."""
        from unittest.mock import MagicMock

        from tests.conftest import create_test_app

        eml_content = b"""From: sender@example.com
Subject: With Attachment
MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="---=_Part"

-----=_Part
Content-Type: text/plain

Body text.
-----=_Part
Content-Type: application/pdf
Content-Disposition: attachment; filename="document.pdf"

PDF CONTENT HERE
-----=_Part--
"""
        eml_path = tmp_path / "emails" / "attach.eml"
        eml_path.parent.mkdir(parents=True)
        eml_path.write_bytes(eml_content)

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_by_id.return_value = ("msg1", "emails/attach.eml", None, None, None, None)
        mock_archive.db.get_email_count.return_value = 100

        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.get("/attachment/msg1/0")
            assert response.status_code == 200
            assert b"PDF CONTENT HERE" in response.data

    def test_download_attachment_wrong_index(self, tmp_path):
        """Wrong attachment index should 404."""
        from unittest.mock import MagicMock

        from tests.conftest import create_test_app

        eml_content = b"""From: sender@example.com
Subject: With Attachment
MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="---=_Part"

-----=_Part
Content-Type: text/plain

Body text.
-----=_Part
Content-Type: application/pdf
Content-Disposition: attachment; filename="document.pdf"

PDF CONTENT
-----=_Part--
"""
        eml_path = tmp_path / "emails" / "attach.eml"
        eml_path.parent.mkdir(parents=True)
        eml_path.write_bytes(eml_content)

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_by_id.return_value = ("msg1", "emails/attach.eml", None, None, None, None)
        mock_archive.db.get_email_count.return_value = 100

        app = create_test_app(mock_archive)
        with app.test_client() as client:
            # Index 99 doesn't exist
            response = client.get("/attachment/msg1/99")
            assert response.status_code == 404


class TestTrustSenderWithConfig:
    """Tests for trust sender with config file."""

    def test_trust_sender_updates_config(self, tmp_path):
        """Trust sender should update config.yaml."""
        from unittest.mock import MagicMock

        from ownmail.yaml_util import load_yaml
        from tests.conftest import create_test_app

        # Create config file
        config_path = tmp_path / "config.yaml"
        config_path.write_text("web:\n  trusted_senders: []\n")

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_count.return_value = 100

        app = create_test_app(mock_archive, config_path=str(config_path))
        with app.test_client() as client:
            # When redirect is "/", returns JSON 200 instead of redirect
            response = client.post(
                "/trust-sender",
                data={"email": "newtrust@example.com", "redirect": "/"},
            )
            assert response.status_code == 200
            assert b"ok" in response.data

            # Check config was updated
            config = load_yaml(config_path)
            assert "newtrust@example.com" in config["web"]["trusted_senders"]

    def test_trust_sender_with_actual_redirect(self, tmp_path):
        """Trust sender should redirect when redirect path is not '/'."""
        from unittest.mock import MagicMock

        from tests.conftest import create_test_app

        # Create config file
        config_path = tmp_path / "config.yaml"
        config_path.write_text("web:\n  trusted_senders: []\n")

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_count.return_value = 100

        app = create_test_app(mock_archive, config_path=str(config_path))
        with app.test_client() as client:
            response = client.post(
                "/trust-sender",
                data={"email": "another@example.com", "redirect": "/email/msg1"},
            )
            assert response.status_code == 302
            assert "/email/msg1" in response.location

    def test_untrust_sender_updates_config(self, tmp_path):
        """Untrust sender should update config.yaml."""
        from unittest.mock import MagicMock

        from ownmail.yaml_util import load_yaml
        from tests.conftest import create_test_app

        # Create config file with trusted sender
        config_path = tmp_path / "config.yaml"
        config_path.write_text("web:\n  trusted_senders:\n    - remove@example.com\n")

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_count.return_value = 100

        app = create_test_app(mock_archive, config_path=str(config_path), trusted_senders=["remove@example.com"])
        with app.test_client() as client:
            response = client.post(
                "/untrust-sender",
                data={"email": "remove@example.com"},
            )
            assert response.status_code == 200

            # Check config was updated
            config = load_yaml(config_path)
            assert "remove@example.com" not in config["web"]["trusted_senders"]


class TestRuntimeConfig:
    """Settings changed at runtime apply to the next request."""

    def test_page_size_respects_runtime_config_change(self, tmp_path):
        """Changing page_size via app.config should take effect immediately."""
        from unittest.mock import MagicMock

        from tests.conftest import create_test_app

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_count.return_value = 100
        mock_archive.search.return_value = []

        # Start with page_size=10
        app = create_test_app(mock_archive, page_size=10)
        with app.test_client() as client:
            client.get("/search?q=hello")
            # Search should use limit=10+1 (fetches one extra to detect "more")
            call_args = mock_archive.search.call_args
            assert call_args[1]["limit"] == 11  # 10 + 1

            mock_archive.search.reset_mock()

            # Simulate settings page changing page_size
            app.config["page_size"] = 50
            client.get("/search?q=hello")
            call_args = mock_archive.search.call_args
            # Should now use limit=50+1
            assert call_args[1]["limit"] == 51  # 50 + 1


class TestExtractBodyContent:
    """Tests for _extract_body_content function."""

    def test_full_html_document(self):
        """Extract body from full HTML document."""
        html = "<html><head><title>Hi</title></head>\n<body>  <p>Hello</p>\n</body></html>"
        result, attributes = _extract_body_content(html)
        assert result == "  <p>Hello</p>\n"
        assert attributes == {}

    def test_preserves_style_tags(self):
        """Style tags from head should be preserved."""
        css = '.red { color: red; --label: "<body><link> &amp; &#60;"; }'
        source = f'<html><head><style>{css}</style></head><body><p class="red">Hi</p></body></html>'
        result, _ = _extract_body_content(source)
        assert result == f'<style>{css}</style>\n<p class="red">Hi</p>'

    def test_preserves_font_links_in_stylesheet_order(self):
        source = (
            "<html><head><style>p {color:red}</style>"
            '<link rel="stylesheet" href="https://fonts.googleapis.com/css?family=Example">'
            "</head><body><style>p {color:blue}</style><p>Text</p></body></html>"
        )
        result, _ = _extract_body_content(source)
        assert result.count("<link ") == 1
        assert result.index("color:red") < result.index("<link ") < result.index("color:blue")

    def test_link_markup_inside_an_attribute_stays_inert(self):
        """A <link> written inside an attribute value is not lifted out as an element."""
        source = (
            '<html><head></head><body><p title="<link rel=stylesheet '
            'href=https://t.test/x.css onerror=pwn()>">Hi</p></body></html>'
        )
        result, _ = _extract_body_content(source)
        assert result == ('<p title="<link rel=stylesheet href=https://t.test/x.css onerror=pwn()>">Hi</p>')

    def test_style_markup_inside_an_attribute_stays_inert(self):
        """A <style> start inside an attribute does not pair with a later real close."""
        source = (
            '<html><head></head><body><p title="<style>">*{display:none}</p>'
            "<style>.x{color:red}</style><p>after</p></body></html>"
        )
        result, _ = _extract_body_content(source)
        assert result == ('<style>.x{color:red}</style>\n<p title="<style>">*{display:none}</p><p>after</p>')

    @pytest.mark.parametrize(("wrapper", "prefix"), [("body", ">"), ("html", "<body>"), ("head", "<body>")])
    @pytest.mark.parametrize("markup", ["<link rel=stylesheet href=https://t.test/x.css>", "<style>"])
    def test_wrapper_attributes_cannot_become_body_content(self, wrapper, prefix, markup):
        source = "<html><head></head><body><p>Message</p></body></html>"
        source = source.replace(f"<{wrapper}>", f'<{wrapper} title="{prefix}{markup}">')
        assert _extract_body_content(source) == ("<p>Message</p>", {})

    def test_extracts_only_body_styling(self):
        source = (
            '<html><body class="sender" id="sender-id" onload="unsafe()" '
            "style=\"background:#eef1f4;margin:0;padding:0;font-family:&quot;Example&quot;;--label:'<body> >'\" "
            'data-bg-urls="https://fixture.test/background.png"><p>Text</p></body></html>'
        )
        result, attributes = _extract_body_content(source)
        assert result == "<p>Text</p>"
        assert attributes == {
            "style": "background:#eef1f4;margin:0;padding:0;font-family:\"Example\";--label:'<body> >'"
        }

    def test_preserves_html5_void_elements(self):
        content = '<picture><source srcset="image.webp"><img src="image.png"></picture><p>After</p>'
        assert _extract_body_content(f"<html><body>{content}</body></html>") == (content, {})

    def test_preserves_text_entities(self):
        content = "<p>&lt;body&gt; &amp; &#60;style&#62; &#x3c;link&#x3e; &nbsp;</p>"
        assert _extract_body_content(f"<html><body>{content}</body></html>") == (content, {})

    @pytest.mark.parametrize("html", ["<p>Just a paragraph</p>", '<p title="<html><head><body>">Text</p>'])
    def test_fragment_passthrough(self, html):
        """HTML fragments without body tag pass through."""
        result, _ = _extract_body_content(html)
        assert result == html

    def test_empty_html(self):
        """Empty content has no body attributes."""
        assert _extract_body_content("") == ("", {})

    def test_none_html(self):
        """None content has no body attributes."""
        assert _extract_body_content(None) == (None, {})

    def test_strips_html_wrapper(self):
        """Strip html/head wrappers from fragments without body."""
        html = "<html><head></head><p>Content</p></html>"
        result, _ = _extract_body_content(html)
        assert "<p>Content</p>" in result
        assert "<html>" not in result


class TestToLocalDatetime:
    """Tests for _to_local_datetime."""

    def test_converts_utc_to_local(self):
        """UTC date string is parsed and converted to local timezone."""
        result = _to_local_datetime("Mon, 15 Jan 2024 10:30:00 +0000")
        assert result is not None
        # Should be aware datetime in local timezone
        assert result.tzinfo is not None
        # The underlying instant should be the same
        from datetime import timezone

        assert result.astimezone(timezone.utc).strftime("%H:%M") == "10:30"

    def test_converts_different_timezone(self):
        """Date with explicit timezone is converted to local."""
        result = _to_local_datetime("Mon, 15 Jan 2024 19:30:00 +0900")
        assert result is not None
        from datetime import timezone

        assert result.astimezone(timezone.utc).strftime("%H:%M") == "10:30"

    def test_converts_to_specified_timezone(self):
        """Date is converted to the specified timezone, not local."""
        from zoneinfo import ZoneInfo

        tokyo = ZoneInfo("Asia/Tokyo")  # UTC+9
        result = _to_local_datetime("Mon, 15 Jan 2024 10:30:00 +0000", tokyo)
        assert result is not None
        assert result.strftime("%H:%M") == "19:30"
        assert str(result.tzinfo) == "Asia/Tokyo"

    def test_empty_string_returns_none(self):
        assert _to_local_datetime("") is None

    def test_none_returns_none(self):
        assert _to_local_datetime(None) is None

    def test_invalid_date_returns_none(self):
        assert _to_local_datetime("not a date") is None


class TestFormatDateShort:
    """Tests for _format_date_short."""

    def test_default_format(self):
        """Default format is '%b %d, %Y'."""
        from datetime import datetime, timezone

        dt = datetime(2026, 3, 15, tzinfo=timezone.utc)
        result = _format_date_short(dt)
        assert result == "Mar 15, 2026"

    def test_different_year_same_format(self):
        """Dates in other years use same default format."""
        from datetime import datetime, timezone

        dt = datetime(2020, 6, 5, tzinfo=timezone.utc)
        result = _format_date_short(dt)
        assert result == "Jun 05, 2020"

    def test_custom_format(self):
        """Custom format string is used when provided."""
        from datetime import datetime, timezone

        dt = datetime(2024, 1, 15, 10, 30, tzinfo=timezone.utc)
        result = _format_date_short(dt, "%Y-%m-%d")
        assert result == "2024-01-15"


class TestFormatDateLong:
    """Tests for _format_date_long."""

    def test_formats_without_timezone(self):
        """Default format does not include timezone."""
        from datetime import datetime, timezone

        dt = datetime(2024, 1, 15, 10, 30, 0, tzinfo=timezone.utc)
        result = _format_date_long(dt)
        assert result == "Mon, 15 Jan 2024 10:30:00"

    def test_custom_format(self):
        """Custom format string is used when provided."""
        from datetime import datetime, timezone

        dt = datetime(2024, 1, 15, 10, 30, 0, tzinfo=timezone.utc)
        result = _format_date_long(dt, "%Y-%m-%d %H:%M")
        assert result == "2024-01-15 10:30"


class TestResolveTimezone:
    """Tests for resolve_timezone."""

    def test_valid_timezone(self):
        from zoneinfo import ZoneInfo

        result = resolve_timezone("America/New_York")
        assert result == ZoneInfo("America/New_York")

    def test_empty_string_returns_none(self):
        assert resolve_timezone("") is None

    def test_none_returns_none(self):
        assert resolve_timezone(None) is None

    def test_invalid_timezone_returns_none(self):
        assert resolve_timezone("Not/ATimezone") is None


class TestGetServerTimezoneName:
    """Tests for _get_server_timezone_name."""

    def test_returns_non_empty_string(self):
        result = _get_server_timezone_name()
        assert isinstance(result, str)
        assert len(result) > 0


class TestTimezoneSettings:
    """Tests for timezone in settings page and create_app."""

    def test_create_app_default_timezone(self, tmp_path):
        """Default timezone is None (server local)."""
        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        app = create_test_app(mock_archive)
        assert app.config["timezone"] is None
        assert app.config["timezone_name"] == ""

    def test_create_app_with_timezone(self, tmp_path):
        """Timezone is set when provided."""
        from zoneinfo import ZoneInfo

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        app = create_test_app(mock_archive, display_timezone="Asia/Tokyo")
        assert app.config["timezone"] == ZoneInfo("Asia/Tokyo")
        assert app.config["timezone_name"] == "Asia/Tokyo"

    def test_settings_page_shows_timezone(self, tmp_path):
        """Settings page shows timezone field with server default."""
        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_count.return_value = 0
        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.get("/settings")
            assert response.status_code == 200
            assert b"Timezone" in response.data or b"timezone" in response.data

    def test_search_uses_configured_timezone(self, tmp_path):
        """Search results use configured timezone for date display."""
        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_count.return_value = 100
        # UTC midnight → Tokyo is +9 hours → still Jan 2
        mock_archive.search.return_value = [
            ("msg1", "test.eml", "Test", "a@b.com", "Thu, 02 Jan 2020 00:00:00 +0000", "snippet", 0)
        ]
        app = create_test_app(mock_archive, display_timezone="Asia/Tokyo")
        with app.test_client() as client:
            response = client.get("/search?q=test")
            assert response.status_code == 200
            # Tokyo time: Jan 2 00:00 UTC = Jan 2 09:00 JST → still 2020
            assert b"2020" in response.data

    def test_search_passes_timezone_to_archive(self, tmp_path):
        """Search passes configured timezone to archive.search."""
        from zoneinfo import ZoneInfo

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_count.return_value = 100
        mock_archive.search.return_value = []
        app = create_test_app(mock_archive, display_timezone="Asia/Tokyo")
        with app.test_client() as client:
            client.get("/search?q=before:2024-01-01")
            mock_archive.search.assert_called_once()
            call_kwargs = mock_archive.search.call_args
            assert call_kwargs.kwargs.get("tz") == ZoneInfo("Asia/Tokyo")


class TestCleanSnippetLxml:
    """Tests for lxml-based HTML stripping in _clean_snippet_text."""

    def test_strips_truncated_tag_at_end(self):
        """Truncated HTML tag at end of string is removed."""
        from ownmail.web import _clean_snippet_text

        text = 'Hello world <meta name="view'
        result = _clean_snippet_text(text)
        assert "<" not in result
        assert "Hello world" in result

    def test_strips_complete_and_partial_tags(self):
        """Both complete and partial HTML tags are stripped."""
        from ownmail.web import _clean_snippet_text

        text = '<p>Hello</p> world <div class="foo'
        result = _clean_snippet_text(text)
        assert "<" not in result
        assert "Hello" in result
        assert "world" in result

    def test_strips_style_and_script_blocks(self):
        """Style and script blocks are fully removed by lxml."""
        from ownmail.web import _clean_snippet_text

        text = "<style>.foo{color:red}</style>Hello<script>alert(1)</script> world"
        result = _clean_snippet_text(text)
        assert "color" not in result
        assert "alert" not in result
        assert "Hello" in result
        assert "world" in result

    def test_plain_text_without_html_unchanged(self):
        """Plain text without HTML tags passes through unchanged."""
        from ownmail.web import _clean_snippet_text

        text = "Just plain text here"
        assert _clean_snippet_text(text) == "Just plain text here"


class TestTrashRoutes:
    """Tests for trash web routes."""

    def test_view_trash_empty(self, tmp_path):
        """Test viewing empty trash."""
        from unittest.mock import MagicMock

        from tests.conftest import create_test_app

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_count.return_value = 10
        mock_archive.db.get_trash_count.return_value = 0
        mock_archive.db.get_trashed_emails.return_value = []
        mock_archive.auto_expire_trash.return_value = 0

        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.get("/trash")
            assert response.status_code == 200
            assert b"Trash is empty" in response.data

    def test_view_trash_with_items(self, tmp_path):
        """Test viewing trash with items."""
        from unittest.mock import MagicMock

        from tests.conftest import create_test_app

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_count.return_value = 10
        mock_archive.db.get_trash_count.return_value = 1
        mock_archive.db.get_trashed_emails.return_value = [
            (
                "abc123",
                "trash/abc123.eml",
                "Test Subject",
                "sender@test.com",
                "2024-01-15T10:00:00",
                "This is a snippet...",
                "2024-01-15T10:00:00",
                "sources/gmail/2024/01/test.eml",
                0,
            )
        ]
        mock_archive.auto_expire_trash.return_value = 0

        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.get("/trash")
            assert response.status_code == 200
            assert b"Test Subject" in response.data

    def test_trash_email_route(self, tmp_path):
        """Test POST /trash/<email_id>."""
        from unittest.mock import MagicMock

        from tests.conftest import create_test_app

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_count.return_value = 10
        mock_archive.db.get_trash_count.return_value = 0
        mock_archive.trash_email.return_value = True
        mock_archive.auto_expire_trash.return_value = 0

        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.post("/trash/abc123")
            assert response.status_code == 204
            mock_archive.trash_email.assert_called_once_with("abc123")

    def test_restore_email_route(self, tmp_path):
        """Test POST /restore/<email_id>."""
        from unittest.mock import MagicMock

        from tests.conftest import create_test_app

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_count.return_value = 10
        mock_archive.db.get_trash_count.return_value = 0
        mock_archive.restore_email.return_value = True
        mock_archive.auto_expire_trash.return_value = 0

        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.post("/restore/abc123")
            assert response.status_code == 204
            mock_archive.restore_email.assert_called_once_with("abc123")

    def test_trash_bulk_route(self, tmp_path):
        """Test POST /trash-bulk."""
        from unittest.mock import MagicMock

        from tests.conftest import create_test_app

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_count.return_value = 10
        mock_archive.db.get_trash_count.return_value = 0
        mock_archive.auto_expire_trash.return_value = 0

        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.post("/trash-bulk", data={"ids": "abc,def"})
            assert response.status_code == 204
            assert mock_archive.trash_email.call_count == 2

    def test_empty_trash_route(self, tmp_path):
        """Test POST /empty-trash."""
        from unittest.mock import MagicMock

        from tests.conftest import create_test_app

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_count.return_value = 10
        mock_archive.db.get_trash_count.return_value = 0
        mock_archive.empty_trash.return_value = 5
        mock_archive.auto_expire_trash.return_value = 0

        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.post("/empty-trash")
            assert response.status_code == 302  # redirect to /trash
            mock_archive.empty_trash.assert_called_once()

    def test_delete_forever_route(self, tmp_path):
        """Test POST /delete-forever."""
        from unittest.mock import MagicMock

        from tests.conftest import create_test_app

        mock_archive = MagicMock()
        mock_archive.archive_dir = tmp_path
        mock_archive.db = mock_archive_db()
        mock_archive.db.get_email_count.return_value = 10
        mock_archive.db.get_trash_count.return_value = 0
        mock_archive.permanently_delete_emails.return_value = 2
        mock_archive.auto_expire_trash.return_value = 0

        app = create_test_app(mock_archive)
        with app.test_client() as client:
            response = client.post("/delete-forever", data={"ids": "abc,def"})
            assert response.status_code == 204
            mock_archive.permanently_delete_emails.assert_called_once_with(["abc", "def"])


class TestServerTimezoneName:
    """Tests for _get_server_timezone_name fallback paths."""

    def test_reads_etc_localtime_symlink(self):
        """A /etc/localtime symlink into zoneinfo/ should yield the zone name."""
        from unittest.mock import patch

        result = MagicMock()
        result.returncode = 0
        result.stdout = "/var/db/timezone/zoneinfo/Asia/Seoul\n"
        with patch("subprocess.run", return_value=result):
            assert _get_server_timezone_name() == "Asia/Seoul"

    def test_falls_back_to_tz_env(self):
        """When readlink fails, the TZ env var should be used."""
        import os
        from unittest.mock import patch

        with patch("subprocess.run", side_effect=OSError("no readlink")):
            with patch.dict(os.environ, {"TZ": "Europe/Paris"}):
                assert _get_server_timezone_name() == "Europe/Paris"

    def test_falls_back_to_utc_offset(self):
        """With no symlink and no TZ, a UTC offset string should be returned."""
        import os
        from unittest.mock import patch

        result = MagicMock()
        result.returncode = 1
        result.stdout = ""
        env = {k: v for k, v in os.environ.items() if k != "TZ"}
        with patch("subprocess.run", return_value=result):
            with patch.dict(os.environ, env, clear=True):
                name = _get_server_timezone_name()
        assert name.startswith("UTC")
        assert ":" in name


class TestSettingsRoutes:
    """Tests for the settings page and its POST handler."""

    @pytest.fixture
    def archive(self, tmp_path):
        archive = MagicMock()
        archive.archive_dir = tmp_path
        archive.db = mock_archive_db()
        archive.db.get_email_count.return_value = 42
        archive.db.get_trash_count.return_value = 3
        archive.auto_expire_trash.return_value = 0
        return archive

    def test_settings_page_without_config_path(self, archive):
        """Settings page should render defaults when no config path is set."""
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/settings")
            assert response.status_code == 200
            assert b"(not set)" in response.data

    def test_settings_page_reads_config(self, archive, tmp_path):
        """Settings page should show values loaded from config.yaml."""
        config = tmp_path / "config.yaml"
        config.write_text("web:\n  page_size: 77\n  brand_name: MyMail\n")
        app = create_test_app(archive, config_path=str(config))
        with app.test_client() as client:
            response = client.get("/settings")
            assert response.status_code == 200
            assert b"77" in response.data
            assert b"MyMail" in response.data

    def test_settings_page_unreadable_config(self, archive, tmp_path):
        """An unreadable config should fall back to defaults, not error."""
        app = create_test_app(archive, config_path=str(tmp_path / "missing.yaml"))
        with app.test_client() as client:
            response = client.get("/settings")
            assert response.status_code == 200

    def test_settings_page_saved_banner(self, archive):
        """?saved=1 should be passed through to the template."""
        app = create_test_app(archive)
        with app.test_client() as client:
            assert client.get("/settings?saved=1").status_code == 200

    def test_save_settings_without_config_path_redirects(self, archive):
        """POST with no config path should redirect without writing."""
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.post("/settings", data={"page_size": "50"})
            assert response.status_code == 302
            assert response.location == "/settings"
            assert app.config["page_size"] == 20

    def test_save_settings_writes_config(self, archive, tmp_path):
        """POST should persist settings to config.yaml and update app config."""
        from ownmail.yaml_util import load_yaml

        config = tmp_path / "config.yaml"
        config.write_text("web:\n  page_size: 20\n")
        app = create_test_app(archive, config_path=str(config))
        with app.test_client() as client:
            response = client.post(
                "/settings",
                data={
                    "page_size": "50",
                    "block_images": "on",
                    "auto_scale": "on",
                    "date_format": "%Y-%m-%d",
                    "detail_date_format": "%Y-%m-%d %H:%M",
                    "timezone": "Asia/Seoul",
                    "brand_name": "MyMail",
                    "trusted_senders": "A@Example.com\n\n b@example.com \n",
                },
            )
            assert response.status_code == 302
            assert response.location == "/settings?saved=1"

        assert app.config["page_size"] == 50
        assert app.config["block_images"] is True
        assert app.config["auto_scale"] is True
        assert app.config["date_format"] == "%Y-%m-%d"
        assert app.config["detail_date_format"] == "%Y-%m-%d %H:%M"
        assert app.config["timezone_name"] == "Asia/Seoul"
        assert app.config["brand_name"] == "MyMail"
        assert app.config["trusted_senders"] == {"a@example.com", "b@example.com"}

        saved = load_yaml(config)["web"]
        assert saved["page_size"] == 50
        assert saved["brand_name"] == "MyMail"
        assert saved["trusted_senders"] == ["a@example.com", "b@example.com"]

    def test_save_settings_unchecked_boxes_are_false(self, archive, tmp_path):
        """Omitted checkboxes should store False, not stay at the old value."""
        config = tmp_path / "config.yaml"
        config.write_text("web: {}\n")
        app = create_test_app(archive, config_path=str(config), block_images=True, auto_scale=True)
        with app.test_client() as client:
            client.post("/settings", data={"page_size": "20"})
        assert app.config["block_images"] is False
        assert app.config["auto_scale"] is False

    def test_save_settings_blank_formats_reset_to_none(self, archive, tmp_path):
        """Empty format fields should clear the configured formats."""
        config = tmp_path / "config.yaml"
        config.write_text("web: {}\n")
        app = create_test_app(archive, config_path=str(config), date_format="%x", detail_date_format="%c")
        with app.test_client() as client:
            client.post("/settings", data={"date_format": "", "detail_date_format": ""})
        assert app.config["date_format"] is None
        assert app.config["detail_date_format"] is None

    def test_save_settings_blank_brand_falls_back(self, archive, tmp_path):
        """A blank brand name should fall back to 'ownmail'."""
        config = tmp_path / "config.yaml"
        config.write_text("web: {}\n")
        app = create_test_app(archive, config_path=str(config), brand_name="Custom")
        with app.test_client() as client:
            client.post("/settings", data={"brand_name": "   "})
        assert app.config["brand_name"] == "ownmail"

    @pytest.mark.parametrize(
        ("submitted", "expected"),
        [("0", 1), ("-5", 1), ("9999", 500), ("notanumber", 20), ("", 20)],
    )
    def test_save_settings_clamps_page_size(self, archive, tmp_path, submitted, expected):
        """Page size should be clamped to 1..500, falling back to 20 if invalid."""
        config = tmp_path / "config.yaml"
        config.write_text("web: {}\n")
        app = create_test_app(archive, config_path=str(config))
        with app.test_client() as client:
            client.post("/settings", data={"page_size": submitted})
        assert app.config["page_size"] == expected

    @pytest.mark.parametrize(
        "content",
        ["archive_root: /mail\nsources: [\n", "- not\n- a mapping\n", "archive_root: /mail\nweb: text\n", None],
    )
    def test_save_settings_keeps_a_config_it_cannot_read(self, archive, tmp_path, content):
        """An unreadable config stays as it is, and nothing changes until a save succeeds."""
        config = tmp_path / "config.yaml"
        if content is not None:
            config.write_text(content)
        app = create_test_app(archive, config_path=str(config))
        before = dict(app.config)
        with app.test_client() as client:
            response = client.post("/settings", data={"page_size": "30", "brand_name": "Renamed"})
        assert response.status_code == 500
        assert "Settings were not saved." in response.get_data(as_text=True)
        # The form keeps what the user entered.
        assert 'value="Renamed"' in response.get_data(as_text=True)
        assert (config.read_text() if config.exists() else None) == content
        assert dict(app.config) == before

    def test_save_settings_reports_a_failed_write(self, archive, tmp_path):
        """A failed write leaves the file and the running settings unchanged."""
        from unittest.mock import patch

        config = tmp_path / "config.yaml"
        config.write_text("archive_root: /mail\nweb: {}\n")
        app = create_test_app(archive, config_path=str(config), verbose=True)
        before = dict(app.config)
        with patch("ownmail.yaml_util.save_yaml", side_effect=OSError("read-only")):
            with app.test_client() as client:
                response = client.post("/settings", data={"page_size": "30"})
        assert response.status_code == 500
        assert "Settings were not saved." in response.get_data(as_text=True)
        assert config.read_text() == "archive_root: /mail\nweb: {}\n"
        assert dict(app.config) == before

    def test_save_settings_fills_an_empty_web_section(self, archive, tmp_path):
        from ownmail.yaml_util import load_yaml

        config = tmp_path / "config.yaml"
        config.write_text("archive_root: /mail\nweb:\n")
        app = create_test_app(archive, config_path=str(config))
        with app.test_client() as client:
            assert client.get("/settings").status_code == 200
            assert client.post("/settings", data={"page_size": "30"}).status_code == 302
        assert load_yaml(config)["archive_root"] == "/mail"
        assert load_yaml(config)["web"]["page_size"] == 30


class TestTrustedSenderPersistence:
    """Tests for trust/untrust routes writing through to config.yaml."""

    @pytest.fixture
    def archive(self, tmp_path):
        archive = MagicMock()
        archive.archive_dir = tmp_path
        archive.db = mock_archive_db()
        archive.db.get_email_count.return_value = 1
        archive.db.get_trash_count.return_value = 0
        archive.auto_expire_trash.return_value = 0
        return archive

    @pytest.mark.parametrize("section", ["web: {}\n", "web:\n"], ids=["no settings", "empty"])
    def test_trust_sender_writes_config(self, archive, tmp_path, section):
        """Trusting a sender should append it to config.yaml."""
        from ownmail.yaml_util import load_yaml

        config = tmp_path / "config.yaml"
        config.write_text(section)
        app = create_test_app(archive, config_path=str(config), verbose=True)
        with app.test_client() as client:
            response = client.post("/trust-sender", data={"email": "New@Example.com", "redirect": "/search"})
            assert response.status_code == 302
        assert "new@example.com" in app.config["trusted_senders"]
        assert load_yaml(config)["web"]["trusted_senders"] == ["new@example.com"]

    def test_trust_sender_is_idempotent(self, archive, tmp_path):
        """Persisted trust also restores process state without rewriting the config."""
        from unittest.mock import patch

        from ownmail.yaml_util import load_yaml

        config = tmp_path / "config.yaml"
        config.write_text("web:\n  trusted_senders:\n    - a@example.com\n")
        before = config.read_bytes()
        app = create_test_app(archive, config_path=str(config))
        with patch("ownmail.web.save_web_config") as save, app.test_client() as client:
            for _ in range(2):
                response = client.post("/trust-sender", data={"email": "a@example.com", "redirect": "/search"})
                assert response.status_code == 302
                assert app.config["trusted_senders"] == {"a@example.com"}
        save.assert_not_called()
        assert config.read_bytes() == before
        assert load_yaml(config)["web"]["trusted_senders"] == ["a@example.com"]

    def test_trust_sender_empty_email_redirects(self, archive):
        """An empty email should redirect without touching the trusted set."""
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.post("/trust-sender", data={"email": "  ", "redirect": "/search"})
            assert response.status_code == 302
            assert response.location == "/search"
        assert app.config["trusted_senders"] == set()

    @pytest.mark.parametrize(
        "redirect_to",
        [
            "https://attacker.invalid",
            "//attacker.invalid",
            "///attacker.invalid",
            "/\\attacker.invalid",
            "/\t/attacker.invalid",
        ],
    )
    @pytest.mark.parametrize("email, saved", [("", False), ("a@example.com", False), ("a@example.com", True)])
    def test_trust_sender_rejects_offsite_redirect(self, archive, tmp_path, email, saved, redirect_to):
        """Targets a browser could resolve to another host get the default response."""
        config = tmp_path / "config.yaml"
        config.write_text("web: {}\n")
        app = create_test_app(archive, config_path=str(config) if saved else None)
        with app.test_client() as client:
            response = client.post("/trust-sender", data={"email": email, "redirect": redirect_to})
        if saved:
            assert response.status_code == 200
            assert response.get_json() == {"status": "ok"}
        else:
            assert response.status_code == 302
            assert response.location == "/"
        assert app.config["trusted_senders"] == ({email} if email else set())

    @pytest.mark.parametrize("operation", ["load_yaml", "save_yaml", "os.replace"])
    @pytest.mark.parametrize("redirect_to", ["/", "/search"])
    def test_trust_sender_config_error_reports_failure_and_allows_retry(
        self, archive, tmp_path, operation, redirect_to
    ):
        """Failed saves report an error without granting trust or changing config."""
        from unittest.mock import patch

        from ownmail.yaml_util import load_yaml

        config = tmp_path / "config.yaml"
        config.write_text("# Preserve unrelated settings\nweb:\n  page_size: 37\n  trusted_senders: [b@example.com]\n")
        before = config.read_bytes()
        app = create_test_app(archive, config_path=str(config), trusted_senders=["b@example.com"], verbose=True)
        target = "ownmail.web_downloads.os.replace" if operation == "os.replace" else f"ownmail.yaml_util.{operation}"
        with app.test_client() as client:
            with patch(target, side_effect=OSError("synthetic private detail")):
                response = client.post("/trust-sender", data={"email": "a@example.com", "redirect": redirect_to})
            assert response.status_code == 500
            assert response.location is None
            error = response.get_json()
            assert error["status"] == "error"
            assert "configuration" in error["message"].lower()
            assert "retry" in error["message"].lower()
            assert "synthetic private detail" not in response.get_data(as_text=True)
            assert str(config) not in response.get_data(as_text=True)
            assert app.config["trusted_senders"] == {"b@example.com"}
            assert config.read_bytes() == before
            assert not list(tmp_path.glob(".ownmail-config-*"))

            retry = client.post("/trust-sender", data={"email": "a@example.com", "redirect": redirect_to})
            assert retry.status_code == (200 if redirect_to == "/" else 302)
        assert app.config["trusted_senders"] == {"a@example.com", "b@example.com"}
        assert load_yaml(config)["web"] == {"page_size": 37, "trusted_senders": ["b@example.com", "a@example.com"]}
        assert config.read_text().startswith("# Preserve unrelated settings\n")

    def test_untrust_sender_writes_config(self, archive, tmp_path):
        """Untrusting a sender should remove it from config.yaml."""
        from unittest.mock import patch

        from ownmail.yaml_util import load_yaml

        config = tmp_path / "config.yaml"
        config.write_text("web:\n  trusted_senders:\n    - a@example.com\n    - b@example.com\n")
        app = create_test_app(archive, config_path=str(config), trusted_senders=["a@example.com"], verbose=True)
        with app.test_client() as client:
            response = client.post("/untrust-sender", data={"email": "A@Example.com"})
            assert response.get_json() == {"status": "ok"}
            with patch("ownmail.web.save_web_config") as save:
                repeated = client.post("/untrust-sender", data={"email": "A@Example.com"})
            assert repeated.get_json() == {"status": "ok"}
            save.assert_not_called()
        assert "a@example.com" not in app.config["trusted_senders"]
        assert load_yaml(config)["web"]["trusted_senders"] == ["b@example.com"]

    def test_untrust_sender_empty_email_errors(self, archive):
        """An empty email should return an error payload."""
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.post("/untrust-sender", data={"email": ""})
            assert response.get_json()["status"] == "error"

    @pytest.mark.parametrize("operation", ["load_yaml", "save_yaml", "os.replace"])
    @pytest.mark.parametrize("next_action", ["/untrust-sender", "/trust-sender"])
    def test_untrust_sender_config_error_preserves_revocation_and_retry(
        self, archive, tmp_path, operation, next_action
    ):
        """Untrust takes effect before a failed save; retry or re-trust remains safe."""
        from unittest.mock import patch

        from ownmail.yaml_util import load_yaml

        config = tmp_path / "config.yaml"
        config.write_text(
            "# Preserve unrelated settings\nweb:\n  page_size: 37\n  trusted_senders: [a@example.com, b@example.com]\n"
        )
        before = config.read_bytes()
        app = create_test_app(
            archive, config_path=str(config), trusted_senders=["a@example.com", "b@example.com"], verbose=True
        )
        observed_trust = []

        def fail_config(*args, **kwargs):
            observed_trust.append(set(app.config["trusted_senders"]))
            raise OSError("synthetic private detail")

        target = "ownmail.web_downloads.os.replace" if operation == "os.replace" else f"ownmail.yaml_util.{operation}"
        with app.test_client() as client:
            with patch(target, side_effect=fail_config):
                response = client.post("/untrust-sender", data={"email": "a@example.com"})
            assert observed_trust == [{"b@example.com"}]
            assert response.status_code == 500
            error = response.get_json()
            assert error["status"] == "error"
            assert "session" in error["message"].lower()
            assert "not saved" in error["message"].lower()
            assert "retry" in error["message"].lower()
            assert "synthetic private detail" not in response.get_data(as_text=True)
            assert str(config) not in response.get_data(as_text=True)
            assert app.config["trusted_senders"] == {"b@example.com"}
            assert config.read_bytes() == before
            assert not list(tmp_path.glob(".ownmail-config-*"))

            retry = client.post(next_action, data={"email": "a@example.com"})
            assert retry.status_code == 200
            assert retry.get_json() == {"status": "ok"}
        expected = ["b@example.com"] if next_action == "/untrust-sender" else ["a@example.com", "b@example.com"]
        assert app.config["trusted_senders"] == set(expected)
        assert load_yaml(config)["web"] == {"page_size": 37, "trusted_senders": expected}
        assert config.read_text().startswith("# Preserve unrelated settings\n")


class TestViewTrash:
    """Tests for the /trash listing route."""

    @pytest.fixture
    def archive(self, tmp_path):
        archive = MagicMock()
        archive.archive_dir = tmp_path
        archive.db = mock_archive_db()
        archive.db.get_email_count.return_value = 5
        archive.db.get_trash_count.return_value = 2
        archive.auto_expire_trash.return_value = 0
        return archive

    def test_renders_rows_with_decoded_headers(self, archive):
        """MIME-encoded subject/sender/snippet should be decoded for display."""
        archive.db.get_trashed_emails.return_value = [
            (
                "id1",
                "f1.eml",
                "=?UTF-8?B?7YWM7Iqk7Yq4?=",
                "=?UTF-8?B?7YWM7Iqk7Yq4?= <k@example.com>",
                "Mon, 1 Jan 2024 10:00:00 +0000",
                "=?UTF-8?B?7YWM7Iqk7Yq4?=",
                "2024-01-02",
                "orig.eml",
                0,
            )
        ]
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/trash")
            assert response.status_code == 200
            assert "테스트".encode() in response.data
            assert b"=?UTF-8?B?" not in response.data

    def test_missing_subject_and_date(self, archive):
        """A row with no subject or date should render placeholders."""
        archive.db.get_trashed_emails.return_value = [("id2", "f2.eml", "", "", "", "", "2024-01-02", "orig.eml", 0)]
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/trash")
            assert response.status_code == 200
            assert b"(No subject)" in response.data

    def test_unparseable_date_falls_back_to_first_token(self, archive):
        """A date that can't be parsed should degrade to its first token."""
        archive.db.get_trashed_emails.return_value = [
            ("id3", "f3.eml", "Subj", "a@example.com", "20240101 garbage", "snip", "2024-01-02", "orig.eml", 0)
        ]
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/trash")
            assert response.status_code == 200
            assert b"20240101" in response.data


class TestRunServer:
    """Tests for run_server startup, guards and teardown."""

    @pytest.fixture
    def archive(self, tmp_path):
        archive = MagicMock()
        archive.archive_dir = tmp_path
        archive.db = mock_archive_db()
        archive.db.get_email_count.return_value = 1
        archive.db.get_trash_count.return_value = 0
        archive.auto_expire_trash.return_value = 0
        return archive

    @pytest.fixture
    def sanitizer(self):
        """A stand-in HtmlSanitizer that reports itself as available."""
        san = MagicMock()
        san.available = True
        return san

    def _patches(self, sanitizer):
        from unittest.mock import patch

        return (
            patch("ownmail.sanitizer.HtmlSanitizer", return_value=sanitizer),
            patch("flask.Flask.run"),
            patch("webbrowser.open"),
        )

    @pytest.mark.parametrize(
        "host,debug,reload",
        [
            ("127.0.0.1", False, False),
            ("127.0.0.1", False, True),
            ("127.0.0.1", True, False),
            ("127.0.0.1", True, True),
            ("localhost", True, False),
            ("::1", True, False),
        ],
    )
    def test_starts_and_stops_sanitizer(self, archive, sanitizer, host, debug, reload):
        """The server should start the sanitizer and stop it on exit."""
        from ownmail.web import run_server

        san_patch, run_patch, _ = self._patches(sanitizer)
        with san_patch, run_patch as mock_run:
            assert run_server(archive, host=host, debug=debug, reload=reload, open_browser=False) is None
        sanitizer.start.assert_called_once_with(install=False)
        sanitizer.stop.assert_called_once()
        mock_run.assert_called_once()
        assert mock_run.call_args.kwargs["host"] == host
        assert mock_run.call_args.kwargs["port"] == 8080
        assert mock_run.call_args.kwargs["debug"] is debug
        assert mock_run.call_args.kwargs["use_reloader"] is (debug or reload)

    def test_stops_sanitizer_when_app_run_raises(self, archive, sanitizer):
        """A crash inside app.run must still stop the sanitizer."""
        from ownmail.web import run_server

        san_patch, run_patch, _ = self._patches(sanitizer)
        with san_patch, run_patch as mock_run:
            mock_run.side_effect = KeyboardInterrupt
            with pytest.raises(KeyboardInterrupt):
                run_server(archive, open_browser=False)
        sanitizer.stop.assert_called_once()

    def test_refuses_to_serve_without_sanitizer(self, archive, sanitizer, capsys):
        """An unavailable sanitizer should abort startup, with its reason, before the app is created."""
        from unittest.mock import patch

        from ownmail.web import run_server

        sanitizer.available = False
        sanitizer.error = "npm install failed.\nInstall them with:\n  npm --prefix /x install --omit=dev"
        san_patch, run_patch, _ = self._patches(sanitizer)
        with (
            san_patch,
            run_patch as mock_run,
            patch("ownmail.web.create_app") as mock_create,
            patch("threading.Timer") as mock_timer,
            pytest.raises(SystemExit) as exc_info,
        ):
            run_server(archive)
        assert exc_info.value.code == 1
        mock_run.assert_not_called()
        mock_create.assert_not_called()
        archive.auto_expire_trash.assert_not_called()
        mock_timer.assert_not_called()
        out = capsys.readouterr().out
        assert "❌ HTML sanitizer failed to start.\n   npm install failed.\n   Install them with:\n" in out
        assert (
            "     npm --prefix /x install --omit=dev\n"
            "   For pipx installs, repair the environment with: pipx reinstall ownmail, then ownmail setup --web\n"
            "   Refusing to serve without sanitization.\n"
        ) in out
        assert "web interface" not in out
        assert "Running at" not in out

    @pytest.mark.parametrize(
        "host,reload,warned",
        [
            ("0.0.0.0", True, True),
            ("mail.example.invalid", True, True),
            ("127.0.0.1", True, False),
            ("0.0.0.0", False, False),
        ],
    )
    def test_reload_on_public_host_warns_but_starts(self, archive, sanitizer, capsys, host, reload, warned):
        """--reload on a non-loopback host still serves, with a warning that it is for local development."""
        from ownmail.web import run_server

        san_patch, run_patch, _ = self._patches(sanitizer)
        with san_patch, run_patch as mock_run:
            run_server(archive, host=host, reload=reload, open_browser=False)
        mock_run.assert_called_once()
        assert mock_run.call_args.kwargs["use_reloader"] is reload
        assert mock_run.call_args.kwargs["debug"] is False
        out = capsys.readouterr().out
        assert ("WARNING: --reload is meant for local development." in out) is warned
        assert "Running at" in out

    @pytest.mark.parametrize("host", ["0.0.0.0", "::", "mail.example.test"])
    def test_debug_with_public_host_is_refused(self, archive, sanitizer, capsys, host):
        """--debug on a non-localhost host must refuse before startup side effects."""
        from unittest.mock import patch

        from ownmail.web import run_server

        san_patch, run_patch, _ = self._patches(sanitizer)
        with (
            san_patch as mock_sanitizer,
            run_patch as mock_run,
            patch("ownmail.web.create_app") as mock_create,
            patch("threading.Timer") as mock_timer,
            pytest.raises(SystemExit) as exc_info,
        ):
            run_server(archive, host=host, debug=True)
        assert exc_info.value.code == 1
        mock_sanitizer.assert_not_called()
        sanitizer.start.assert_not_called()
        sanitizer.stop.assert_not_called()
        mock_create.assert_not_called()
        archive.auto_expire_trash.assert_not_called()
        mock_run.assert_not_called()
        mock_timer.assert_not_called()
        out = capsys.readouterr().out
        assert "ERROR: --debug cannot be used with non-localhost --host" in out
        assert "remote code execution" in out
        assert "web interface" not in out
        assert "Running at" not in out

    def test_public_host_warns(self, archive, sanitizer, capsys):
        """Binding to a public host should print a network exposure warning."""
        from ownmail.web import run_server

        san_patch, run_patch, _ = self._patches(sanitizer)
        with san_patch, run_patch as mock_run:
            run_server(archive, host="0.0.0.0", reload=True, open_browser=False)
        assert mock_run.call_args.kwargs["debug"] is False
        assert mock_run.call_args.kwargs["use_reloader"] is True
        assert "WARNING: Binding to non-localhost address" in capsys.readouterr().out

    def test_verbose_and_block_images_notices(self, archive, sanitizer, capsys):
        """Verbose, image-blocking and trusted-sender notices should print."""
        from ownmail.web import run_server

        san_patch, run_patch, _ = self._patches(sanitizer)
        with san_patch, run_patch:
            run_server(
                archive,
                verbose=True,
                block_images=True,
                trusted_senders=["a@example.com"],
                open_browser=False,
            )
        out = capsys.readouterr().out
        assert "Verbose logging enabled" in out
        assert "Remote content blocked by default" in out
        assert "Trusted senders: 1" in out

    def test_opens_browser_when_requested(self, archive, sanitizer):
        """open_browser should schedule a webbrowser.open on the bound host."""
        from unittest.mock import patch

        from ownmail.web import run_server

        san_patch, run_patch, browser_patch = self._patches(sanitizer)
        with san_patch, run_patch, browser_patch as mock_open:
            with patch("threading.Timer") as mock_timer:
                run_server(archive, port=9999, open_browser=True)
                mock_timer.assert_called_once()
                # Invoke the scheduled callback directly rather than waiting.
                mock_timer.call_args.args[1]()
        mock_open.assert_called_once_with("http://127.0.0.1:9999")

    def test_wildcard_host_maps_to_localhost_url(self, archive, sanitizer):
        """A 0.0.0.0 bind should open localhost, not the wildcard address."""
        from unittest.mock import patch

        from ownmail.web import run_server

        san_patch, run_patch, browser_patch = self._patches(sanitizer)
        with san_patch, run_patch, browser_patch as mock_open:
            with patch("threading.Timer") as mock_timer:
                run_server(archive, host="0.0.0.0", port=8080, open_browser=True)
                mock_timer.call_args.args[1]()
        mock_open.assert_called_once_with("http://localhost:8080")

    @pytest.mark.parametrize("mode", [{"debug": True}, {"reload": True}])
    @pytest.mark.parametrize("child", [False, True])
    def test_reloader_opens_browser_only_in_parent(self, archive, sanitizer, mode, child):
        """The supervisor launches one browser across all server restarts."""
        import os
        from unittest.mock import patch

        from ownmail.web import run_server

        san_patch, run_patch, _ = self._patches(sanitizer)
        env = {k: v for k, v in os.environ.items() if k != "WERKZEUG_RUN_MAIN"}
        if child:
            env["WERKZEUG_RUN_MAIN"] = "true"
        with san_patch, run_patch:
            with patch.dict(os.environ, env, clear=True):
                with patch("threading.Timer") as mock_timer:
                    run_server(archive, **mode, open_browser=True)
        assert mock_timer.call_count == (0 if child else 1)

    def test_reload_refreshes_templates(self, archive, sanitizer, tmp_path):
        import os
        from unittest.mock import patch

        from flask import render_template

        from ownmail.web import run_server

        template = tmp_path / "reload.html"
        template.write_text("Before")

        def check_template_reload(app, **kwargs):
            app.template_folder = str(tmp_path)
            with app.test_request_context():
                assert render_template("reload.html") == "Before"
                previous_mtime = template.stat().st_mtime
                template.write_text("After")
                os.utime(template, (previous_mtime + 2, previous_mtime + 2))
                assert render_template("reload.html") == "After"

        san_patch, _, _ = self._patches(sanitizer)
        with san_patch, patch("flask.Flask.run", autospec=True, side_effect=check_template_reload):
            run_server(archive, reload=True, open_browser=False)


class TestViewEmailRendering:
    """Tests for /email/<id> against real .eml files on disk."""

    @pytest.fixture
    def archive(self, tmp_path):
        """A mock archive backed by a real directory of .eml files."""
        archive = MagicMock()
        archive.archive_dir = tmp_path
        archive.db = mock_archive_db()
        archive.db.get_email_count.return_value = 1
        archive.db.get_trash_count.return_value = 0
        archive.db.get_labels_for_email.return_value = []
        archive.auto_expire_trash.return_value = 0
        return archive

    def _store(self, archive, raw, name="mail.eml", trashed_at=None):
        """Write `raw` to the archive dir and wire up the DB lookup."""
        (archive.archive_dir / name).write_bytes(raw)
        archive.db.get_email_by_id.return_value = ("id1", name, "2024-01-01", "hash", "a@example.com", trashed_at)
        return name

    def test_plain_text_email(self, archive):
        """A simple text email should render its subject, sender and body."""
        self._store(
            archive,
            b"From: Alice <alice@example.com>\r\nTo: bob@example.com\r\n"
            b"Subject: Hello\r\nDate: Mon, 1 Jan 2024 10:00:00 +0000\r\n\r\n"
            b"This is the body text.\r\n"
            b"Visit https://example.test/unsubscribe?email=alice@example.com&confirm=yes\r\n"
            b"Contact helper@example.test\r\n",
        )
        sanitizer = MagicMock()
        app = create_app(archive, sanitizer=sanitizer)
        with app.test_client() as client:
            response = client.get("/email/id1")
        assert response.status_code == 200
        assert b"Hello" in response.data
        assert b"alice@example.com" in response.data
        assert b"This is the body text." in response.data
        body = message_content(response.data, plain=True)
        url = "https://example.test/unsubscribe?email=alice@example.com&confirm=yes"
        assert [(link.get("href"), link.text_content()) for link in body.xpath(".//a")] == [
            (url, url),
            ("mailto:helper@example.test", "helper@example.test"),
        ]
        sanitizer.sanitize.assert_not_called()

    def test_missing_file_is_404(self, archive):
        """A DB row whose file is gone should 404 rather than error."""
        archive.db.get_email_by_id.return_value = ("id1", "gone.eml", "d", "h", "a@example.com", None)
        app = create_test_app(archive)
        with app.test_client() as client:
            assert client.get("/email/id1").status_code == 404

    def test_mime_encoded_headers_are_decoded(self, archive):
        """Encoded-word subject and sender should be decoded for display."""
        self._store(
            archive,
            b"From: =?UTF-8?B?7YWM7Iqk7Yq4?= <k@example.com>\r\n"
            b"Subject: =?UTF-8?B?7YWM7Iqk7Yq4?=\r\n"
            b"Date: Mon, 1 Jan 2024 10:00:00 +0000\r\n\r\nbody\r\n",
        )
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/email/id1")
        assert "테스트".encode() in response.data
        assert b"=?UTF-8?B?" not in response.data

    def test_html_body_preferred_over_plain_text(self, archive):
        """When both parts exist, the HTML alternative should win."""
        raw = (
            b"From: a@example.com\r\nSubject: Multi\r\n"
            b"Date: Mon, 1 Jan 2024 10:00:00 +0000\r\n"
            b'MIME-Version: 1.0\r\nContent-Type: multipart/alternative; boundary="b1"\r\n\r\n'
            b"--b1\r\nContent-Type: text/plain\r\n\r\nplain version\r\n"
            b"--b1\r\nContent-Type: text/html\r\n\r\n<p>html version</p>\r\n"
            b"--b1--\r\n"
        )
        self._store(archive, raw)
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/email/id1")
        assert b"html version" in response.data

    @pytest.mark.parametrize(
        "part_headers",
        [
            b'Content-Type: application/pdf\r\nContent-Disposition: attachment; filename="report.pdf"',
            b'Content-Type: application/pdf\r\nContent-Disposition: inline; filename="report.pdf"',
            b'Content-Type: application/pdf; name="report.pdf"',
        ],
        ids=["attachment", "inline", "content-type-name"],
    )
    def test_attachments_are_listed(self, archive, part_headers):
        """An attachment part should appear with its name and size."""
        raw = (
            b"From: a@example.com\r\nSubject: With attachment\r\n"
            b"Date: Mon, 1 Jan 2024 10:00:00 +0000\r\n"
            b'MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary="b1"\r\n\r\n'
            b"--b1\r\nContent-Type: text/plain\r\n\r\nsee attached\r\n"
            b"--b1\r\n" + part_headers + b"\r\n\r\nPDFDATA\r\n--b1--\r\n"
        )
        self._store(archive, raw)
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/email/id1")
        assert response.status_code == 200
        document = html.fromstring(response.data)
        names = document.find_class("ownmail-attachment-name")
        assert [(name.text_content().strip(), name.get("href")) for name in names] == [
            ("report.pdf", "/attachment/id1/0/report.pdf")
        ]
        assert document.find_class("ownmail-attachment-meta")[0].text_content() == "PDF · 7 B"
        assert b"see attached" in response.data

    def test_mixed_attachment_links_select_the_listed_parts(self, archive):
        """Detail links select the same parts when dispositions differ."""
        raw = (
            b"From: a@example.com\r\nSubject: Mixed attachments\r\n"
            b'MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary="b1"\r\n\r\n'
            b"--b1\r\nContent-Type: text/plain\r\n\r\nsee both attached\r\n"
            b"--b1\r\nContent-Type: application/pdf\r\n"
            b'Content-Disposition: inline; filename="first.pdf"\r\n\r\nFIRST PDF\r\n'
            b"--b1\r\nContent-Type: application/pdf\r\n"
            b'Content-Disposition: attachment; filename="second.pdf"\r\n\r\nSECOND PDF\r\n'
            b"--b1--\r\n"
        )
        self._store(archive, raw)
        with create_test_app(archive).test_client() as client:
            response = client.get("/email/id1")
            assert response.status_code == 200
            document = html.fromstring(response.data)
            links = document.find_class("ownmail-attachment-name")
            assert [(link.text_content().strip(), link.get("href")) for link in links] == [
                ("first.pdf", "/attachment/id1/0/first.pdf"),
                ("second.pdf", "/attachment/id1/1/second.pdf"),
            ]
            for link, payload in zip(links, [b"FIRST PDF", b"SECOND PDF"]):
                preview = client.get(link.get("href"))
                assert preview.status_code == 200
                assert preview.data == payload
            assert client.get("/attachment/id1/2").status_code == 404
        assert b"see both attached" in response.data

    @staticmethod
    def _attachment_links(document):
        return [
            (link.text_content().strip(), link.get("href")) for link in document.find_class("ownmail-attachment-name")
        ]

    def test_parts_after_an_embedded_message_are_kept(self, archive):
        """Parts following a digest entry still reach the body and the attachment list."""
        raw = (
            b"From: list@example.com\r\nSubject: Digest\r\n"
            b'MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary="b1"\r\n\r\n'
            b"--b1\r\nContent-Type: message/rfc822\r\n\r\n"
            b"From: inner@example.com\r\nSubject: Inner subject\r\n"
            b'Content-Type: multipart/mixed; boundary="b2"\r\n\r\n'
            b"--b2\r\nContent-Type: text/plain\r\n\r\ninner body text\r\n"
            b"--b2\r\nContent-Type: application/pdf\r\n"
            b'Content-Disposition: attachment; filename="nested.pdf"\r\n\r\nNESTED PDF\r\n'
            b"--b2--\r\n"
            b"--b1\r\nContent-Type: text/plain\r\n\r\nlist footer\r\n"
            b"--b1\r\nContent-Type: application/pdf\r\n"
            b'Content-Disposition: attachment; filename="after.pdf"\r\n\r\nAFTER PDF\r\n'
            b"--b1--\r\n"
        )
        self._store(archive, raw)
        with create_test_app(archive).test_client() as client:
            response = client.get("/email/id1")
            assert b"list footer" in response.data
            assert b"Inner subject" in response.data
            assert b"inner body text" in response.data
            links = self._attachment_links(html.fromstring(response.data))
            assert links == [
                ("nested.pdf", "/attachment/id1/0/nested.pdf"),
                ("after.pdf", "/attachment/id1/1/after.pdf"),
            ]
            for (_, href), payload in zip(links, [b"NESTED PDF", b"AFTER PDF"]):
                assert client.get(href + "?download").data == payload
            assert client.get("/attachment/id1/2").status_code == 404

    def test_attached_message_is_listed_and_downloads_the_message(self, archive):
        """An attached message downloads as the message it holds, ahead of its own attachments."""
        embedded = (
            b"From: inner@example.com\r\n"
            b"Subject: A forwarded subject long enough that re-serializing would fold this header line\r\n"
            b'Content-Type: multipart/mixed; boundary="b2"\r\n\r\n'
            b"--b2\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Transfer-Encoding: 8bit\r\n\r\n"
            b"forwarded caf\xc3\xa9\r\n"
            b"--b2\r\nContent-Type: application/pdf\r\n"
            b'Content-Disposition: attachment; filename="inner.pdf"\r\n\r\nINNER PDF\r\n'
            b"--b2--\r\n"
        )
        raw = (
            b"From: a@example.com\r\nSubject: Fwd\r\n"
            b'MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary="b1"\r\n\r\n'
            b"--b1\r\nContent-Type: text/plain\r\n\r\nsee the attached message\r\n"
            b'--b1\r\nContent-Type: message/rfc822; name="forwarded.eml"\r\n'
            b'Content-Disposition: attachment; filename="forwarded.eml"\r\n\r\n' + embedded + b"--b1--\r\n"
        )
        self._store(archive, raw)
        with create_test_app(archive).test_client() as client:
            response = client.get("/email/id1")
            assert b"see the attached message" in response.data
            assert "forwarded café" in response.data.decode()
            document = html.fromstring(response.data)
            assert self._attachment_links(document) == [
                ("forwarded.eml", "/attachment/id1/0/forwarded.eml"),
                ("inner.pdf", "/attachment/id1/1/inner.pdf"),
            ]
            assert document.find_class("ownmail-attachment-meta")[0].text_content() == f"EML · {len(embedded)} B"
            assert client.get("/attachment/id1/0/forwarded.eml").data == embedded
            assert client.get("/attachment/id1/1/inner.pdf?download").data == b"INNER PDF"

    @pytest.mark.parametrize(
        ("content_type", "payload"),
        [(b"text/plain", b"Visible body"), (b"text/html", b"<p>Visible body</p>")],
        ids=["plain", "html"],
    )
    def test_named_inline_text_remains_in_body(self, archive, content_type, payload):
        """A filename on an inline text part must not hide the message body."""
        raw = (
            b"From: a@example.com\r\nSubject: Named body\r\n"
            b'MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary="b1"\r\n\r\n'
            b"--b1\r\nContent-Type: " + content_type + b"\r\n"
            b'Content-Disposition: inline; filename="body.txt"\r\n\r\n' + payload + b"\r\n--b1--\r\n"
        )
        self._store(archive, raw)
        with create_test_app(archive).test_client() as client:
            response = client.get("/email/id1")
        assert response.status_code == 200
        assert (
            message_content(response.data, plain=content_type == b"text/plain").text_content().strip() == "Visible body"
        )

    def test_embedded_digest_message_is_rendered(self, archive):
        """A message/rfc822 part should be surfaced as a digest entry."""
        raw = (
            b"From: list@example.com\r\nSubject: Digest\r\n"
            b"Date: Mon, 1 Jan 2024 10:00:00 +0000\r\n"
            b'MIME-Version: 1.0\r\nContent-Type: multipart/digest; boundary="b1"\r\n\r\n'
            b"--b1\r\nContent-Type: message/rfc822\r\n\r\n"
            b"From: inner@example.com\r\nSubject: Inner subject\r\n"
            b"To: list@example.com\r\nReply-To: inner@example.com\r\n"
            b"Date: Mon, 1 Jan 2024 09:00:00 +0000\r\n"
            b"Content-Type: text/plain\r\n\r\ninner body text\r\n"
            b"--b1--\r\n"
        )
        self._store(archive, raw)
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/email/id1")
        assert b"inner@example.com" in response.data
        assert b"Inner subject" in response.data
        assert b"inner body text" in response.data

    def test_labels_are_shown(self, archive):
        """Labels from the database should render on the page."""
        self._store(archive, b"From: a@example.com\r\nSubject: S\r\n\r\nbody\r\n")
        archive.db.get_labels_for_email.return_value = ["Work", "Important"]
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/email/id1")
        assert b"Work" in response.data
        assert b"Important" in response.data

    def test_system_label_chip_uses_its_canonical_name(self, archive):
        """A localized folder name should read as the role it means."""
        self._store(archive, b"From: a@example.com\r\nSubject: S\r\n\r\nbody\r\n")
        archive.db.get_labels_for_email.return_value = ["Entwürfe"]
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/email/id1")
        assert b"Drafts" in response.data
        assert b"role%3Adrafts" in response.data
        # The raw string is what the archive holds, so it stays visible.
        assert "Entwürfe".encode() in response.data

    def test_gmail_user_label_chip_keeps_its_name(self, archive):
        """TASK-26: on Gmail, 'Junk' is the owner's label, not the role."""
        self._store(archive, b"From: a@example.com\r\nSubject: S\r\n\r\nbody\r\n")
        archive.db.gmail_accounts = frozenset({"a@example.com"})
        archive.db.get_labels_for_email.return_value = ["Junk", "[Gmail]/Trash"]
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/email/id1")
        assert b"label%3A%22Junk%22" in response.data
        assert b"role%3Aspam" not in response.data
        assert b"role%3Atrash" in response.data
        # Trash alone is the place for mail deleted in ownmail.
        assert b"Trash (server)" in response.data

    def test_imap_folder_chip_still_resolves_by_name(self, archive):
        self._store(archive, b"From: a@example.com\r\nSubject: S\r\n\r\nbody\r\n")
        archive.db.get_labels_for_email.return_value = ["Junk"]
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/email/id1")
        assert b"role%3Aspam" in response.data

    def test_chips_collapse_labels_that_share_a_role(self, archive):
        """Two spellings of 'sent' say one thing about the message."""
        self._store(archive, b"From: a@example.com\r\nSubject: S\r\n\r\nbody\r\n")
        archive.db.get_labels_for_email.return_value = ["SENT", "[Gmail]/Sent Mail"]
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/email/id1")
        assert response.data.count(b'class="ownmail-label ownmail-clickable-label"') == 1
        assert b"SENT, [Gmail]/Sent Mail" in response.data

    def test_ephemeral_label_is_not_offered_as_a_chip(self, archive):
        """UNREAD only exists in old archives, and searching it is an error."""
        self._store(archive, b"From: a@example.com\r\nSubject: S\r\n\r\nbody\r\n")
        archive.db.get_labels_for_email.return_value = ["UNREAD", "Work"]
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/email/id1")
        assert b"UNREAD" not in response.data
        assert b"Work" in response.data

    def test_stale_state_label_is_not_offered_as_a_chip(self, archive):
        """INBOX says where the message was at capture, not where it is."""
        self._store(archive, b"From: a@example.com\r\nSubject: S\r\n\r\nbody\r\n")
        archive.db.get_labels_for_email.return_value = ["INBOX", "DRAFT", "Work"]
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/email/id1")
        assert b"INBOX" not in response.data
        assert b"DRAFT" not in response.data
        assert b"Work" in response.data

    def test_a_user_label_named_like_a_system_one_still_gets_a_chip(self, archive):
        """The stale rule matches label ids exactly — 'Trash' is a real label."""
        self._store(archive, b"From: a@example.com\r\nSubject: S\r\n\r\nbody\r\n")
        archive.db.get_labels_for_email.return_value = ["Archive", "Trash"]
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/email/id1")
        assert b"Archive" in response.data
        assert b"Trash" in response.data

    def test_trashed_email_renders(self, archive):
        """A trashed email should still be viewable."""
        self._store(archive, b"From: a@example.com\r\nSubject: S\r\n\r\nbody\r\n", trashed_at="2024-02-01")
        app = create_test_app(archive)
        with app.test_client() as client:
            assert client.get("/email/id1").status_code == 200

    def test_verbose_logs_timings(self, archive, capsys):
        """Verbose mode should print lookup and parse timings."""
        self._store(archive, b"From: a@example.com\r\nSubject: S\r\n\r\nbody\r\n")
        app = create_test_app(archive, verbose=True)
        with app.test_client() as client:
            client.get("/email/id1")
        out = capsys.readouterr().out
        assert "DB lookup took" in out
        assert "Email parsing took" in out


class TestRawAndDownloadRoutes:
    """Tests for /raw, /print, /download and /attachment."""

    @pytest.fixture
    def archive(self, tmp_path):
        archive = MagicMock()
        archive.archive_dir = tmp_path
        archive.db = mock_archive_db()
        archive.db.get_email_count.return_value = 1
        archive.db.get_trash_count.return_value = 0
        archive.auto_expire_trash.return_value = 0
        return archive

    ATTACHMENT_EML = (
        b"From: a@example.com\r\nSubject: With attachment\r\n"
        b'MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary="b1"\r\n\r\n'
        b"--b1\r\nContent-Type: text/plain\r\n\r\nsee attached\r\n"
        b"--b1\r\nContent-Type: application/pdf\r\n"
        b'Content-Disposition: attachment; filename="report.pdf"\r\n\r\n'
        b"PDFDATA\r\n--b1--\r\n"
    )

    def _store(self, archive, raw, name="mail.eml"):
        (archive.archive_dir / name).write_bytes(raw)
        archive.db.get_email_by_id.return_value = ("id1", name, "2024-01-01", "hash", "a@example.com", None)

    def test_raw_shows_source(self, archive):
        """The raw view should show the file path and message source."""
        self._store(archive, b"From: a@example.com\r\nSubject: Raw test\r\n\r\nbody\r\n")
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/raw/id1")
        assert response.status_code == 200
        assert b"Subject: Raw test" in response.data
        assert b"mail.eml" in response.data

    def test_raw_unknown_id_is_404(self, archive):
        """An unknown email id should 404."""
        archive.db.get_email_by_id.return_value = None
        app = create_test_app(archive)
        with app.test_client() as client:
            assert client.get("/raw/nope").status_code == 404

    def test_raw_missing_file_is_404(self, archive):
        """A missing file should 404 rather than raise."""
        archive.db.get_email_by_id.return_value = ("id1", "gone.eml", "d", "h", "a@example.com", None)
        app = create_test_app(archive)
        with app.test_client() as client:
            assert client.get("/raw/id1").status_code == 404

    def test_raw_rejects_path_traversal(self, archive, tmp_path):
        """A filename escaping the archive dir must be refused."""
        outside = tmp_path.parent / "outside.eml"
        outside.write_bytes(b"secret")
        archive.db.get_email_by_id.return_value = (
            "id1",
            f"../{outside.name}",
            "d",
            "h",
            "a@example.com",
            None,
        )
        app = create_test_app(archive)
        with app.test_client() as client:
            assert client.get("/raw/id1").status_code == 404

    HTML_EML = (
        b"Authentication-Results: mx.example.net; dmarc=pass header.from=example.com\r\n"
        b"From: Sender <a@example.com>\r\nTo: b@example.com\r\nSubject: Print test\r\n"
        b"MIME-Version: 1.0\r\nContent-Type: text/html\r\n\r\n"
        b'<p id="copy">Printable body</p><img src="https://fixture.test/i.png" width="4" height="2">\r\n'
    )

    @pytest.mark.parametrize(
        ("query", "trusted", "blocked"),
        [
            ("", [], True),
            ("", ["a@example.com"], False),
            ("?images=load", [], False),
            ("?images=block", ["a@example.com"], True),
        ],
    )
    def test_print_presents_message_with_reader_remote_content_decision(self, archive, query, trusted, blocked):
        """The Print page embeds the message as PDF export does, under the reader's CSP for the request."""
        self._store(archive, self.HTML_EML)
        app = create_test_app(archive, block_images=True, trusted_senders=trusted)
        with app.test_client() as client:
            headers = {"Referer": "http://localhost/email/id1"}
            reader = client.get("/email/id1" + query, headers=headers)
            response = client.get("/print/id1" + query, headers=headers)
        assert response.status_code == 200
        assert response.headers["Content-Security-Policy"] == reader.headers["Content-Security-Policy"]
        assert response.headers["Content-Security-Policy"].startswith(IMAGE_BLOCKING_CSP if blocked else MESSAGE_CSP)
        tree = html.fromstring(response.data)
        assert tree.xpath('//div[@id="ownmail-pdf-body"]/div[@id="ownmail-email-content"]/p[@id="copy"]')
        assert tree.xpath("//h1/text()") == ["Print test"]
        assert not tree.xpath("//iframe | //nav | //*[contains(@class, 'ownmail-reader-actions')]")
        assert [urlsplit(src).path for src in tree.xpath("//script/@src")] == ["/static/message-print.js"]
        assert [script.text for script in tree.xpath("//script")] == [None]
        assert ("fixture.test" in tree.xpath("//img/@src")[0]) is not blocked
        assert bool(tree.xpath('//p[@class="ownmail-pdf-note"]')) is blocked
        link = html.fromstring(reader.data).xpath('//a[span="Print"]')[0]
        assert link.get("href") == "/print/id1?images=" + ("block" if blocked else "load")
        assert link.get("target") == "_blank"

    def test_reader_offers_print_for_plain_text(self, archive):
        """A plain-text message links to its Print page too."""
        self._store(archive, b"From: a@example.com\r\nSubject: Plain\r\n\r\nplain body\r\n")
        app = create_test_app(archive)
        with app.test_client() as client:
            reader = client.get("/email/id1")
            response = client.get(html.fromstring(reader.data).xpath('//a[span="Print"]/@href')[0])
        assert response.status_code == 200
        assert html.fromstring(response.data).xpath('//pre[@class="ownmail-email-content-plain"]/text()') == [
            "plain body\n"
        ]

    def test_print_unknown_message_is_404(self, archive):
        """An unknown message has no Print page."""
        archive.db.get_email_by_id.return_value = None
        app = create_test_app(archive)
        with app.test_client() as client:
            assert client.get("/print/nope").status_code == 404

    def test_print_reports_failed_sanitization(self, archive):
        """A failed sanitization answers 503 instead of printing escaped markup."""

        class FailingSanitizer:
            available = True

            def sanitize(self, body):
                return html_escape(body), True, False

            def stop(self):
                pass

        self._store(archive, self.HTML_EML)
        app = create_test_app(archive, sanitizer=FailingSanitizer())
        with app.test_client() as client:
            response = client.get("/print/id1")
        assert response.status_code == 503
        assert b"Printable body" not in response.data

    def test_print_does_not_start_an_unavailable_sanitizer(self, archive):
        """After a failed restart, Print answers 503 as the reader serves escaped markup.

        start() runs outside the sanitizer's lock, so a request must never call it.
        """

        class StoppedSanitizer:
            available = True
            started = False

            def start(self, install=False):
                self.started = self.available = True

            def sanitize(self, body):
                return html_escape(body), True, False

            def stop(self):
                pass

        sanitizer = StoppedSanitizer()
        self._store(archive, self.HTML_EML)
        app = create_test_app(archive, sanitizer=sanitizer)
        sanitizer.available = False
        with app.test_client() as client:
            response = client.get("/print/id1")
        assert response.status_code == 503
        assert not sanitizer.started

    def test_download_returns_eml(self, archive):
        """The download route should return the .eml as an attachment."""
        self._store(archive, b"From: a@example.com\r\nSubject: D\r\n\r\nbody\r\n")
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/download/id1")
        assert response.status_code == 200
        assert b"Subject: D" in response.data
        assert "attachment" in response.headers["Content-Disposition"]

    def test_download_unknown_id_is_404(self, archive):
        """An unknown id should 404."""
        archive.db.get_email_by_id.return_value = None
        app = create_test_app(archive)
        with app.test_client() as client:
            assert client.get("/download/nope").status_code == 404

    def test_attachment_download(self, archive):
        """The attachment route should return the decoded payload."""
        self._store(archive, self.ATTACHMENT_EML)
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/attachment/id1/0")
        assert response.status_code == 200
        assert response.data == b"PDFDATA"
        assert "report.pdf" in response.headers["Content-Disposition"]

    def test_attachment_index_out_of_range_is_404(self, archive):
        """An index past the last attachment should 404."""
        self._store(archive, self.ATTACHMENT_EML)
        app = create_test_app(archive)
        with app.test_client() as client:
            assert client.get("/attachment/id1/5").status_code == 404

    def test_attachment_unknown_id_is_404(self, archive):
        """An unknown email id should 404."""
        archive.db.get_email_by_id.return_value = None
        app = create_test_app(archive)
        with app.test_client() as client:
            assert client.get("/attachment/nope/0").status_code == 404

    def test_attachment_missing_file_is_404(self, archive):
        """A missing .eml file should 404."""
        archive.db.get_email_by_id.return_value = ("id1", "gone.eml", "d", "h", "a@example.com", None)
        app = create_test_app(archive)
        with app.test_client() as client:
            assert client.get("/attachment/id1/0").status_code == 404

    def test_attachment_rejects_path_traversal(self, archive, tmp_path):
        """A filename escaping the archive dir must be refused."""
        outside = tmp_path.parent / "outside2.eml"
        outside.write_bytes(b"secret")
        archive.db.get_email_by_id.return_value = ("id1", f"../{outside.name}", "d", "h", "a@example.com", None)
        app = create_test_app(archive)
        with app.test_client() as client:
            assert client.get("/attachment/id1/0").status_code == 404


class TestCleanSnippetText:
    """Tests for _clean_snippet_text."""

    def test_strips_leading_mime_headers(self):
        """MIME headers leaked into the body should be removed."""
        from ownmail.web import _clean_snippet_text

        text = "Content-Type: text/plain; charset=UTF-8\nContent-Transfer-Encoding: 7bit\nReal body here"
        assert _clean_snippet_text(text) == "Real body here"

    def test_strips_html_tags(self):
        """HTML tags should be removed, keeping visible text."""
        from ownmail.web import _clean_snippet_text

        assert _clean_snippet_text("<p>Hello <b>World</b></p>") == "Hello World"

    def test_drops_style_and_script_but_keeps_tail_text(self):
        """Text after a removed element must not be lost."""
        from ownmail.web import _clean_snippet_text

        result = _clean_snippet_text("<div><style>p{color:red}</style>Visible text</div>")
        assert "Visible text" in result
        assert "color:red" not in result

    def test_removes_zero_width_padding(self):
        """Invisible preheader padding should be stripped."""
        from ownmail.web import _clean_snippet_text

        assert _clean_snippet_text("Real​‌‍﻿ text") == "Real text"

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("Hello&#8199;&#x2007;&nbsp;world", "Hello world"),
            ("Hello&zwnj;&#8203; world", "Hello world"),
            ("Fish &amp; chips", "Fish & chips"),
            ("Use &lt;tag&gt; &amp;lt;literal&amp;gt;", "Use <tag> &lt;literal&gt;"),
            ("<p>Use &lt;tag&gt; &amp;lt;literal&amp;gt;</p>", "Use <tag> &lt;literal&gt;"),
        ],
    )
    def test_decodes_entities_once_before_cleaning_padding(self, text, expected):
        from ownmail.web import _clean_snippet_text

        assert _clean_snippet_text(text) == expected

    def test_regex_fallback_when_lxml_fails(self):
        """If lxml raises, tags should still be stripped by regex."""
        from unittest.mock import patch

        from ownmail.web import _clean_snippet_text

        with patch("lxml.html.fromstring", side_effect=ValueError("bad")):
            result = _clean_snippet_text(
                "<style>x{}</style><script>y</script><p>Hello&#8199;&zwnj;&lt;world&gt; &amp;lt;literal&amp;gt;</p>"
            )
        assert result == "Hello <world> &lt;literal&gt;"

    def test_empty_input(self):
        """Empty text should stay empty."""
        from ownmail.web import _clean_snippet_text

        assert _clean_snippet_text("") == ""


class TestLinkify:
    """Tests for _linkify."""

    @pytest.mark.parametrize("url", ["https://example.com/page", "HTTP://example.test/page"])
    def test_urls_become_links(self, url):
        """A bare URL should be wrapped in an anchor."""
        from ownmail.web import _linkify

        result = html.fromstring(_linkify(f"Visit {url} today"))
        (link,) = result.xpath(".//a")
        assert link.attrib == {"href": url, "target": "_blank", "rel": "noopener noreferrer"}
        assert link.text_content() == url
        assert result.text_content() == f"Visit {url} today"

    @pytest.mark.parametrize(
        ("address", "linked"),
        [("alice@example.com", True), ("ALICE@Example.COM", True), ("reader@exampKe.test", False)],
    )
    def test_emails_become_mailto_links(self, address, linked):
        """Keep existing ASCII email matching independently of URL case folding."""
        from ownmail.web import _linkify

        result = html.fromstring(_linkify(f"Contact {address} now"))
        links = result.xpath(".//a")
        assert len(links) == int(linked)
        if linked:
            assert links[0].attrib == {"href": f"mailto:{address}", "rel": "noopener noreferrer"}
            assert links[0].text_content() == address
        assert result.text_content() == f"Contact {address} now"

    @pytest.mark.parametrize(
        "url",
        [
            "https://example.com/unsubscribe?email=alice@example.com",
            "https://example.test/preferences?email=alice@example.com&other=bob@example.test",
            "https://example.test/users/alice@example.com/profile",
            "https://example.test/#alice@example.com",
            "HTTP://example.test/preferences?email=Alice@Example.COM",
            "https://alice@example.com/path",
        ],
    )
    def test_email_inside_url_is_not_double_linked(self, url):
        """Keep the original URL intact in one anchor's href and display text."""
        from ownmail.web import _linkify

        result = _linkify(url)
        assert "mailto:" not in result
        assert result.count("<a ") == 1
        (link,) = html.fromstring(result).xpath(".//a")
        assert link.attrib == {"href": url, "target": "_blank", "rel": "noopener noreferrer"}
        assert link.text_content() == url
        assert not link.xpath(".//a")

    def test_url_spans_leave_surrounding_emails_linkable(self):
        """Adjacent text keeps email links while multiple URL spans stay atomic."""
        from ownmail.web import _linkify

        first = "https://example.test/?email=alice@example.com&confirm=yes"
        second = "http://example.test/#bob@example.test"
        text = f"Contact first@example.test ({first}) or second@example.test [{second}]"
        result = _linkify(text)
        assert result.count("<a ") == 4
        tree = html.fromstring(result)
        assert [(link.get("href"), link.text_content()) for link in tree.xpath(".//a")] == [
            ("mailto:first@example.test", "first@example.test"),
            (first, first),
            ("mailto:second@example.test", "second@example.test"),
            (second, second),
        ]
        assert tree.text_content() == text

    def test_html_is_escaped(self):
        """Raw HTML in the text must be escaped, not emitted."""
        from ownmail.web import _linkify

        url = "https://example.test/?email=alice@example.com&confirm=yes"
        text = f'<script>alert(1)</script> <img src=x onerror=alert(2)> & "quoted" {url}'
        result = _linkify(text)
        assert "<script>" not in result
        assert "&lt;script&gt;" in result
        tree = html.fromstring(result)
        assert not tree.xpath(".//script | .//img | .//*[@onerror]")
        assert tree.text_content() == text
        (link,) = tree.xpath(".//a")
        assert link.get("href") == url

    def test_quoted_lines_are_marked_up(self):
        """URL and email linking preserves the quote and embedded-header wrappers."""
        from ownmail.web import _linkify

        url = "https://example.test/?email=alice@example.com&confirm=yes"
        result = html.fragment_fromstring(
            _linkify(f"> quoted reply {url}\nFrom: helper@example.test\nSubject: {url}\nnormal line"),
            create_parent="div",
        )
        (quoted,) = result.find_class("ownmail-quote-content")
        assert quoted.text_content() == f" quoted reply {url}"
        assert quoted.xpath(".//a/@href") == [url]
        labels = result.find_class("ownmail-email-header-label")
        assert [label.text for label in labels] == ["From:", "Subject:"]
        assert result.xpath(".//a/@href") == [url, "mailto:helper@example.test", url]
        assert "normal line" in result.text_content()


class TestSearchRoute:
    """Tests for the /search route's sorting, paging and formatting."""

    @pytest.fixture
    def archive(self, tmp_path):
        archive = MagicMock()
        archive.archive_dir = tmp_path
        archive.db = mock_archive_db()
        archive.db.get_email_count.return_value = 100
        archive.db.get_trash_count.return_value = 0
        archive.auto_expire_trash.return_value = 0
        archive.search.return_value = []
        return archive

    def _row(self, i=1, subject="Subject", sender="a@example.com", date="Mon, 1 Jan 2024 10:00:00 +0000", snippet="s"):
        return (f"id{i}", f"f{i}.eml", subject, sender, date, snippet, 0)

    def test_empty_query_lists_newest_first(self, archive):
        """With no query, results should be sorted newest-first."""
        app = create_test_app(archive)
        with app.test_client() as client:
            client.get("/search")
        assert archive.search.call_args.kwargs["sort"] == "date_desc"

    @pytest.mark.parametrize(
        "query", ["label:Work", "after:2024-01-31", "after:2024/1/31 before:4/16/2024", "-AFTER:2024-1-31"]
    )
    def test_filter_only_query_switches_off_relevance(self, archive, query):
        """A query with only filters has no relevance signal, so sort by date."""
        app = create_test_app(archive)
        with app.test_client() as client:
            client.get("/search", query_string={"q": query, "sort": "relevance"})
        assert archive.search.call_args.kwargs["sort"] == "date_desc"

    def test_text_query_defaults_to_newest_first(self, archive):
        """Text searches select newest first unless a sort is requested."""
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/search?q=invoice")
        assert archive.search.call_args.kwargs["sort"] == "date_desc"
        tree = html.fromstring(response.data)
        assert tree.xpath('//*[@id="ownmail-list-menu"]//input[@name="sort"][@checked]/@value') == ["date_desc"]

    def test_date_filter_alone_sorts_by_date(self, archive):
        """before:/after: filters alone should not use relevance."""
        app = create_test_app(archive)
        with app.test_client() as client:
            client.get("/search?q=after:2024-01-01")
        assert archive.search.call_args.kwargs["sort"] == "date_desc"

    def test_invalid_sort_falls_back(self, archive):
        """An unrecognized sort value should fall back to newest first."""
        app = create_test_app(archive)
        with app.test_client() as client:
            client.get("/search?q=invoice&sort=bogus")
        assert archive.search.call_args.kwargs["sort"] == "date_desc"

    @pytest.mark.parametrize(
        ("query", "sort"),
        [
            ("", "date_asc"),
            ("", "date_desc"),
            ("invoice", "date_asc"),
            ("invoice", "date_desc"),
            ("invoice", "relevance"),
        ],
    )
    def test_explicit_sort_is_honoured(self, archive, query, sort):
        """The requested order stays selected and survives pagination."""
        archive.search.return_value = [self._row(i) for i in range(2)]
        app = create_test_app(archive, page_size=1)
        with app.test_client() as client:
            response = client.get("/search", query_string={"q": query, "sort": sort, "page": 2})
        assert archive.search.call_args.kwargs["sort"] == sort
        tree = html.fromstring(response.data)
        assert tree.xpath('//*[@id="ownmail-list-menu"]//input[@name="sort"][@checked]/@value') == [sort]
        for label, page in [("Previous page", 1), ("Next page", 3)]:
            assert set(tree.xpath(f'//a[@aria-label="{label}"]/@href')) == {
                f"/search?q={query}&sort={sort}&page={page}"
            }

    def test_pagination_offset(self, archive):
        """Page 3 at 20 per page should request offset 40."""
        app = create_test_app(archive, page_size=20)
        with app.test_client() as client:
            client.get("/search?q=invoice&page=3")
        assert archive.search.call_args.kwargs["offset"] == 40
        assert archive.search.call_args.kwargs["limit"] == 21

    def test_extra_row_signals_more_pages(self, archive):
        """Fetching per_page+1 rows should trim the extra and offer page 2."""
        archive.search.return_value = [self._row(i, subject=f"Subject {i}") for i in range(4)]
        app = create_test_app(archive, page_size=3)
        with app.test_client() as client:
            response = client.get("/search?q=invoice")
        assert response.status_code == 200
        assert b"Subject 2" in response.data
        assert b"Subject 3" not in response.data
        assert b"page=2" in response.data

    def test_mime_headers_in_results_are_decoded(self, archive):
        """Encoded-word subject/sender/snippet should be decoded in the list."""
        archive.search.return_value = [
            self._row(
                subject="=?UTF-8?B?7YWM7Iqk7Yq4?=",
                sender="=?UTF-8?B?7YWM7Iqk7Yq4?= <k@e.com>",
                snippet="=?UTF-8?B?7YWM7Iqk7Yq4?=",
            )
        ]
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/search?q=x")
        assert "테스트".encode() in response.data
        assert b"=?UTF-8?B?" not in response.data

    def test_snippet_entities_render_as_text(self, archive):
        archive.search.return_value = [self._row(snippet="Hello&#8199;world &lt;img src=x onerror=alert(1)&gt;")]
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/search?q=is:active")
        assert response.status_code == 200
        tree = html.fromstring(response.data)
        snippet = tree.xpath('//span[@class="ownmail-email-snippet"]')[0]
        assert snippet.text_content() == "Hello world <img src=x onerror=alert(1)>"
        assert len(snippet) == 0

    def test_missing_subject_placeholder(self, archive):
        """A result with no subject should show a placeholder."""
        archive.search.return_value = [self._row(subject="")]
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/search?q=x")
        assert b"(No subject)" in response.data

    @pytest.mark.parametrize(
        ("date", "shown"),
        [
            ("2024-01-15", "2024-01-15"),
            ("garbage in the header", "garbage"),
            (" ", "No date"),
            ("", "No date"),
            (None, "No date"),
        ],
    )
    def test_unreadable_date_shows_its_first_word(self, archive, date, shown):
        archive.search.return_value = [self._row(date=date)]
        app = create_test_app(archive)
        with app.test_client() as client:
            page = client.get("/search?q=x").text
        assert page.partition('<span id="date-')[2].partition(">")[2].startswith(f"{shown}</span>")

    def test_verbose_logs_search_timing(self, archive, capsys):
        """Verbose mode should log the query and its duration."""
        app = create_test_app(archive, verbose=True)
        with app.test_client() as client:
            client.get("/search?q=invoice")
        out = capsys.readouterr().out
        assert "Searching for: invoice" in out
        assert "Search took" in out

    def test_verbose_logs_search_error(self, archive, capsys):
        """A search failure should be logged and rendered as an error."""
        # Query has to parse cleanly to reach search() at all — an unbalanced
        # paren is now rejected before that, and is covered separately below.
        archive.search.side_effect = RuntimeError("fts5 syntax error")
        app = create_test_app(archive, verbose=True)
        with app.test_client() as client:
            response = client.get("/search?q=bad")
        assert response.status_code == 200
        assert b"fts5 syntax error" in response.data
        assert "Search error: fts5 syntax error" in capsys.readouterr().out

    def test_parse_error_is_shown_instead_of_no_results(self, archive):
        """A malformed query used to render as an empty archive."""
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/search?q=bad(")
        assert response.status_code == 200
        assert b"Unclosed parenthesis" in response.data
        assert b"No results found" not in response.data
        archive.search.assert_not_called()

    def test_unknown_role_error_reaches_the_page(self, archive):
        """The role: message names the valid slugs, which is only useful if seen."""
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/search?q=role:starred")
        assert b"Unknown role" in response.data
        assert b"inbox" in response.data

    def test_parse_error_skips_the_fts_quoting_hint(self, archive):
        """The quoting hint is for cryptic FTS5 errors, not for a clear message."""
        app = create_test_app(archive)
        with app.test_client() as client:
            parse = client.get("/search?q=role:starred")
            archive.search.side_effect = RuntimeError("fts5 syntax error")
            fts = client.get("/search?q=bad")
        assert b"Try quoting phrases" not in parse.data
        assert b"Try quoting phrases" in fts.data


class TestTrashMutationRoutes:
    """Tests for the trash/restore/bulk routes' failure paths."""

    @pytest.fixture
    def archive(self, tmp_path):
        archive = MagicMock()
        archive.archive_dir = tmp_path
        archive.db = mock_archive_db()
        archive.db.get_email_count.return_value = 1
        archive.db.get_trash_count.return_value = 0
        archive.auto_expire_trash.return_value = 0
        return archive

    def test_trash_unknown_email_is_404(self, archive):
        """Trashing an email that isn't there should 404."""
        archive.trash_email.return_value = False
        app = create_test_app(archive)
        with app.test_client() as client:
            assert client.post("/trash/nope").status_code == 404

    def test_restore_unknown_email_is_404(self, archive):
        """Restoring an email that isn't in trash should 404."""
        archive.restore_email.return_value = False
        app = create_test_app(archive)
        with app.test_client() as client:
            assert client.post("/restore/nope").status_code == 404

    def test_restore_bulk(self, archive):
        """Bulk restore should restore each listed id."""
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.post("/restore-bulk", data={"ids": "a,b,c"})
        assert response.status_code == 204
        assert archive.restore_email.call_count == 3

    def test_bulk_routes_ignore_blank_ids(self, archive):
        """Empty segments in the id list should be skipped."""
        app = create_test_app(archive)
        with app.test_client() as client:
            client.post("/trash-bulk", data={"ids": "a,,  ,b"})
        assert archive.trash_email.call_count == 2

    def test_delete_forever_with_no_ids_does_nothing(self, archive):
        """An empty id list should not call through to the archive."""
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.post("/delete-forever", data={"ids": ""})
        assert response.status_code == 204
        archive.permanently_delete_emails.assert_not_called()


class TestDecodeHeaderFallback:
    """Tests for decode_header's manual regrouping fallback."""

    def test_split_multibyte_across_encoded_words(self):
        """A multi-byte char split across encoded-words should be rejoined."""
        import base64 as b64

        raw = "테스트 제목".encode()
        first = b64.b64encode(raw[:5]).decode().rstrip("=")
        second = b64.b64encode(raw[5:]).decode().rstrip("=")
        result = decode_header(f"=?utf-8?B?{first}?= =?utf-8?B?{second}?=")
        assert "=?" not in result

    def test_non_encoded_value_passes_through(self):
        """A value with no encoded-words should be returned unchanged."""
        assert decode_header("Plain Subject") == "Plain Subject"

    def test_header_object_is_stringified(self):
        """A Header object should be converted before decoding."""
        from email.header import Header

        assert decode_header(Header("Plain Subject", "us-ascii")) == "Plain Subject"

    def test_none_and_empty_return_empty(self):
        """Falsy header values should yield an empty string."""
        assert decode_header(None) == ""
        assert decode_header("") == ""

    def test_quoted_printable_encoded_word(self):
        """A Q-encoded word should decode."""
        assert decode_header("=?utf-8?Q?caf=C3=A9?=") == "café"


class TestInlineImagesAndSanitizer:
    """Tests for cid: image inlining and the sanitizer hook in view_email."""

    @pytest.fixture
    def archive(self, tmp_path):
        archive = MagicMock()
        archive.archive_dir = tmp_path
        archive.db = mock_archive_db()
        archive.db.get_email_count.return_value = 1
        archive.db.get_trash_count.return_value = 0
        archive.db.get_labels_for_email.return_value = []
        archive.auto_expire_trash.return_value = 0
        return archive

    def _store(self, archive, raw, name="mail.eml"):
        (archive.archive_dir / name).write_bytes(raw)
        archive.db.get_email_by_id.return_value = ("id1", name, "2024-01-01", "hash", "a@example.com", None)

    CID_EML = (
        b"From: a@example.com\r\nSubject: Inline\r\n"
        b'MIME-Version: 1.0\r\nContent-Type: multipart/related; boundary="b1"\r\n\r\n'
        b"--b1\r\nContent-Type: text/html\r\n\r\n"
        b'<p>See <img src="cid:logo123"></p>\r\n'
        b"--b1\r\nContent-Type: image/gif\r\nContent-ID: <logo123>\r\n"
        b"Content-Transfer-Encoding: base64\r\n\r\n"
        b"R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7\r\n"
        b"--b1--\r\n"
    )

    @pytest.mark.parametrize("named", [False, True], ids=["unnamed", "named-inline"])
    def test_cid_reference_becomes_data_uri(self, archive, named):
        """A cid: image reference should be replaced with an inline data URI."""
        raw = self.CID_EML
        if named:
            raw = raw.replace(
                b"Content-ID: <logo123>\r\n",
                b'Content-ID: <logo123>\r\nContent-Disposition: inline; filename="logo.gif"\r\n',
            )
        self._store(archive, raw)
        app = create_test_app(archive)
        with app.test_client() as client:
            response = client.get("/email/id1")
        assert b"cid:logo123" not in response.data
        assert b"data:image/gif;base64," in response.data
        names = html.fromstring(response.data).find_class("ownmail-attachment-name")
        assert [name.text_content().strip() for name in names] == (["logo.gif"] if named else [])

    def test_sanitizer_is_applied_to_html_bodies(self, archive):
        """The configured sanitizer should receive the HTML body."""
        self._store(archive, self.CID_EML)
        sanitizer = MagicMock()
        sanitizer.sanitize.return_value = ("<p>sanitized</p>", False, True)
        app = create_app(archive, sanitizer=sanitizer)
        with app.test_client() as client:
            response = client.get("/email/id1")
        sanitizer.sanitize.assert_called_once()
        assert b"sanitized" in response.data

    def test_verbose_logs_sanitization(self, archive, capsys):
        """Verbose mode should log the sanitization step."""
        self._store(archive, self.CID_EML)
        app = create_test_app(archive, verbose=True)
        with app.test_client() as client:
            client.get("/email/id1")
        assert "Sanitizing HTML" in capsys.readouterr().out

    def test_plain_text_body_skips_the_sanitizer(self, archive):
        """A message with no HTML part should not invoke the sanitizer."""
        self._store(archive, b"From: a@example.com\r\nSubject: S\r\n\r\njust text\r\n")
        sanitizer = MagicMock()
        app = create_app(archive, sanitizer=sanitizer)
        with app.test_client() as client:
            client.get("/email/id1")
        sanitizer.sanitize.assert_not_called()


class TestTimezoneOffsetHelpers:
    """Tests for the timezone offset helpers."""

    def test_offset_for_known_zone(self):
        """A valid IANA zone should produce a signed HH:MM offset."""
        from ownmail.web import _get_timezone_offset

        offset = _get_timezone_offset("Asia/Seoul")
        assert offset == "+09:00"

    def test_offset_for_unknown_zone_is_empty(self):
        """An unresolvable zone name should yield an empty offset."""
        from ownmail.web import _get_timezone_offset

        assert _get_timezone_offset("Not/AZone") == ""

    def test_timezone_list_is_labelled(self):
        """The settings dropdown list should carry value/label pairs."""
        from ownmail.web import _get_timezone_list_with_offsets

        items = _get_timezone_list_with_offsets()
        assert items
        assert all(set(item) == {"value", "label"} for item in items)
        assert any(item["value"] == "Asia/Seoul" and "+09:00" in item["label"] for item in items)


class TestLinkifyQuoting:
    """Tests for _linkify's quote-level rendering."""

    def test_nested_quote_levels_are_nested_divs(self):
        """Deeper quote levels should open further nested blocks."""
        from ownmail.web import _linkify

        result = _linkify("> level one\n>> level two\nback to normal")
        assert result.count("ownmail-quote") >= 2
        assert "level one" in result
        assert "level two" in result
        assert "back to normal" in result

    def test_quote_block_is_closed_when_level_drops(self):
        """Returning to depth zero should close the opened quote blocks."""
        from ownmail.web import _linkify

        result = _linkify(">> deep\nshallow")
        assert result.count("<div") == result.count("</div>")

    def test_blank_quoted_line_gets_nbsp(self):
        """An empty quoted line should still render a row."""
        from ownmail.web import _linkify

        assert "&nbsp;" in _linkify(">\n> text")

    def test_blank_plain_line_gets_nbsp(self):
        """An empty unquoted line should render as a blank row."""
        from ownmail.web import _linkify

        assert "&nbsp;" in _linkify("first\n\nsecond")


class TestParseRecipientsQuoting:
    """Tests for parse_recipients with quoted display names."""

    def test_comma_inside_quoted_name_is_not_a_separator(self):
        """A comma inside a quoted display name must not split the entry."""
        result = parse_recipients('"Doe, John" <john@example.com>, jane@example.com')
        assert len(result) == 2
        assert result[0]["email"] == "john@example.com"
        assert result[1]["email"] == "jane@example.com"

    def test_empty_string_yields_no_recipients(self):
        """An empty recipients header should produce no entries."""
        assert parse_recipients("") == []

    def test_blank_segments_are_skipped(self):
        """Stray commas should not create empty entries."""
        assert len(parse_recipients("a@example.com, , b@example.com")) == 2

    def test_raw_value_is_preserved(self):
        """The original text of each entry should be kept."""
        result = parse_recipients("John <john@example.com>")
        assert result[0]["raw"] == "John <john@example.com>"


class TestCreateAppStartup:
    """Tests for create_app's startup behaviour."""

    def _archive(self, tmp_path):
        archive = MagicMock()
        archive.archive_dir = tmp_path
        archive.db = mock_archive_db()
        archive.db.get_email_count.return_value = 1
        archive.db.get_trash_count.return_value = 0
        return archive

    def test_expired_trash_is_announced(self, tmp_path, capsys):
        """Trash expired at startup should be reported."""
        archive = self._archive(tmp_path)
        archive.auto_expire_trash.return_value = 6

        create_test_app(archive)

        assert "Auto-expired 6 email(s) from trash" in capsys.readouterr().out

    def test_expiry_failure_does_not_block_startup(self, tmp_path):
        """A failure expiring trash must not prevent the app from starting."""
        archive = self._archive(tmp_path)
        archive.auto_expire_trash.side_effect = OSError("db locked")

        app = create_test_app(archive)

        with app.test_client() as client:
            assert client.get("/search").status_code == 200

    @pytest.mark.parametrize("given", ["missing", "unavailable"])
    def test_requires_an_available_sanitizer(self, tmp_path, given):
        """Without an available sanitizer, create_app refuses before any startup work."""
        from ownmail.sanitizer import HtmlSanitizer

        archive = self._archive(tmp_path)
        # A sanitizer that was never started, or whose start failed, is unavailable.
        options = {} if given == "missing" else {"sanitizer": HtmlSanitizer()}

        with pytest.raises(ValueError, match="requires a started, available HTML sanitizer"):
            create_app(archive, **options)

        archive.auto_expire_trash.assert_not_called()


class TestDecodeHtmlBodyCharsetEdges:
    """Tests for _decode_html_body's charset-resolution edge cases."""

    def test_invalid_meta_charset_falls_through(self):
        """A meta charset naming an unknown codec should not stop decoding."""
        from ownmail.message_content import _decode_html_body

        html = '<html><head><meta charset="not-a-codec"></head><body>hello</body></html>'
        assert "hello" in _decode_html_body(html.encode(), None)

    def test_meta_charset_that_fails_validation_falls_through(self):
        """A meta charset producing garbage should be rejected in favour of detection."""
        from ownmail.message_content import _decode_html_body

        html = '<html><head><meta charset="ascii"></head><body>안녕하세요 반갑습니다</body></html>'
        assert "안녕하세요" in _decode_html_body(html.encode(), None)

    def test_meta_alias_is_mapped(self):
        """A ks_c_5601-1987 meta charset should be treated as cp949."""
        from ownmail.message_content import _decode_html_body

        html = '<html><head><meta charset="ks_c_5601-1987"></head><body>안녕하세요 반갑습니다</body></html>'
        assert "안녕하세요" in _decode_html_body(html.encode("cp949"), None)

    def test_undecodable_html_degrades(self):
        """HTML no codec handles cleanly should still return a string."""
        from ownmail.message_content import _decode_html_body

        assert isinstance(_decode_html_body(bytes(range(0x80, 0x100)) * 2, None), str)


class TestDecodeHeaderCharsetChain:
    """Tests for decode_header's charset fallback chain and manual recovery."""

    def test_declared_charset_is_used(self):
        """A correctly declared charset should decode the encoded-word."""
        import base64 as b64

        encoded = b64.b64encode("한글".encode("euc-kr")).decode()
        assert decode_header(f"=?euc-kr?B?{encoded}?=") == "한글"

    def test_charset_unknown_is_skipped(self):
        """A charset of UNKNOWN should be ignored in favour of the chain."""
        import base64 as b64

        encoded = b64.b64encode("테스트".encode()).decode()
        assert decode_header(f"=?unknown?B?{encoded}?=") == "테스트"

    def test_wrong_declared_charset_falls_through(self):
        """A charset that yields replacement chars should be rejected."""
        import base64 as b64

        encoded = b64.b64encode("테스트".encode()).decode()
        result = decode_header(f"=?iso-2022-kr?B?{encoded}?=")
        assert "�" not in result

    def test_cyrillic_encoded_word(self):
        """A cp1251 encoded-word should decode to Cyrillic."""
        import base64 as b64

        encoded = b64.b64encode("Привет".encode("cp1251")).decode()
        assert decode_header(f"=?cp1251?B?{encoded}?=") == "Привет"

    def test_manual_fallback_when_standard_decoding_raises(self):
        """If email.header.decode_header raises, the manual path should recover."""
        import base64 as b64
        from unittest.mock import patch

        encoded = b64.b64encode("테스트".encode()).decode()
        value = f"=?utf-8?B?{encoded}?="
        with patch("email.header.decode_header", side_effect=ValueError("malformed")):
            assert decode_header(value) == "테스트"

    def test_manual_fallback_without_encoded_words_returns_input(self):
        """With nothing to regroup, the original value should come back."""
        from unittest.mock import patch

        with patch("email.header.decode_header", side_effect=ValueError("malformed")):
            assert decode_header("=?just-a-broken-marker") == "=?just-a-broken-marker"

    def test_manual_fallback_with_undecodable_base64_returns_input(self):
        """Base64 that will not decode should leave the value untouched."""
        from unittest.mock import patch

        value = "=?utf-8?B?!!!not-base64!!!?="
        with patch("email.header.decode_header", side_effect=ValueError("malformed")):
            assert decode_header(value) == value

    def test_manual_fallback_ignores_q_encoded_words(self):
        """The manual path only regroups B-encoded words; Q words pass through."""
        from unittest.mock import patch

        value = "=?utf-8?Q?caf=C3=A9?="
        with patch("email.header.decode_header", side_effect=ValueError("malformed")):
            assert decode_header(value) == value


class TestViewEmailMultipartVariants:
    """Further /email/<id> tests across multipart shapes."""

    @pytest.fixture
    def archive(self, tmp_path):
        archive = MagicMock()
        archive.archive_dir = tmp_path
        archive.db = mock_archive_db()
        archive.db.get_email_count.return_value = 1
        archive.db.get_trash_count.return_value = 0
        archive.db.get_labels_for_email.return_value = []
        archive.auto_expire_trash.return_value = 0
        return archive

    def _get(self, archive, raw):
        (archive.archive_dir / "mail.eml").write_bytes(raw)
        archive.db.get_email_by_id.return_value = ("id1", "mail.eml", "d", "h", "a@example.com", None)
        app = create_test_app(archive)
        with app.test_client() as client:
            return client.get("/email/id1")

    def test_attachment_inside_embedded_message_is_listed(self, archive):
        """An attachment nested in a message/rfc822 part should be listed."""
        raw = (
            b"From: list@example.com\r\nSubject: Digest\r\n"
            b'MIME-Version: 1.0\r\nContent-Type: multipart/digest; boundary="b1"\r\n\r\n'
            b"--b1\r\nContent-Type: message/rfc822\r\n\r\n"
            b"From: inner@example.com\r\nSubject: Inner\r\n"
            b'Content-Type: multipart/mixed; boundary="b2"\r\n\r\n'
            b"--b2\r\nContent-Type: text/plain\r\n\r\ninner body\r\n"
            b"--b2\r\nContent-Type: application/pdf\r\n"
            b'Content-Disposition: attachment; filename="nested.pdf"\r\n\r\nDATA\r\n'
            b"--b2--\r\n--b1--\r\n"
        )
        response = self._get(archive, raw)
        assert b"nested.pdf" in response.data

    def test_embedded_message_with_minimal_headers(self, archive):
        """A digest entry with only a body should still render."""
        raw = (
            b"From: list@example.com\r\nSubject: Digest\r\n"
            b'MIME-Version: 1.0\r\nContent-Type: multipart/digest; boundary="b1"\r\n\r\n'
            b"--b1\r\nContent-Type: message/rfc822\r\n\r\n"
            b"Content-Type: text/plain\r\n\r\nbare inner body\r\n--b1--\r\n"
        )
        response = self._get(archive, raw)
        assert b"bare inner body" in response.data

    def test_malformed_embedded_message_is_skipped(self, archive):
        """A message/rfc822 part that cannot be read should not break the page."""
        raw = (
            b"From: list@example.com\r\nSubject: Digest\r\n"
            b'MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary="b1"\r\n\r\n'
            b"--b1\r\nContent-Type: text/plain\r\n\r\nmain body\r\n"
            b"--b1\r\nContent-Type: message/rfc822\r\n\r\n\r\n--b1--\r\n"
        )
        response = self._get(archive, raw)
        assert response.status_code == 200
        assert b"main body" in response.data

    def test_multiple_text_parts_are_joined(self, archive):
        """Several text/plain parts should all appear in the body."""
        raw = (
            b"From: a@example.com\r\nSubject: S\r\n"
            b'MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary="b1"\r\n\r\n'
            b"--b1\r\nContent-Type: text/plain\r\n\r\nfirst chunk\r\n"
            b"--b1\r\nContent-Type: text/plain\r\n\r\nsecond chunk\r\n--b1--\r\n"
        )
        response = self._get(archive, raw)
        assert b"first chunk" in response.data
        assert b"second chunk" in response.data

    def test_non_image_content_id_part_is_not_inlined(self, archive):
        """A Content-ID on a non-image part should not become a data URI."""
        raw = (
            b"From: a@example.com\r\nSubject: S\r\n"
            b'MIME-Version: 1.0\r\nContent-Type: multipart/related; boundary="b1"\r\n\r\n'
            b"--b1\r\nContent-Type: text/html\r\n\r\n<p>body</p>\r\n"
            b"--b1\r\nContent-Type: application/pdf\r\nContent-ID: <doc1>\r\n\r\nDATA\r\n--b1--\r\n"
        )
        response = self._get(archive, raw)
        assert response.status_code == 200
        assert b"data:application/pdf" not in response.data

    def test_html_single_part_message(self, archive):
        """A non-multipart HTML message should render its HTML body."""
        raw = b"From: a@example.com\r\nSubject: S\r\nContent-Type: text/html\r\n\r\n<p>single html</p>\r\n"
        response = self._get(archive, raw)
        assert b"single html" in response.data

    def test_empty_body_renders(self, archive):
        """A message with no body at all should still render."""
        raw = b"From: a@example.com\r\nSubject: Empty\r\n\r\n"
        response = self._get(archive, raw)
        assert response.status_code == 200
        assert b"Empty" in response.data


class TestLabelSidebar:
    """Tests for the label navigation in the sidebar."""

    @pytest.fixture
    def archive(self, tmp_path):
        archive = MagicMock()
        archive.archive_dir = tmp_path
        archive.db = mock_archive_db(
            get_email_count=9,
            get_label_counts={"Work": 4, "receipts": 2, "INBOX": 5, "[Gmail]/Sent Mail": 3},
            get_role_counts={"inbox": 5, "sent": 3},
            get_system_labels={"INBOX", "[Gmail]/Sent Mail"},
        )
        archive.auto_expire_trash.return_value = 0
        archive.search.return_value = []
        return archive

    def _nav(self, archive, path="/search"):
        app = create_test_app(archive)
        with app.test_client() as client:
            return client.get(path).data.decode()

    def test_system_roles_replace_the_hardcoded_entries(self, archive):
        """The sidebar used to offer All Mail and Trash and nothing else."""
        html = self._nav(archive)
        assert ">Inbox<" in html
        assert ">Sent<" in html
        assert "q=role%3Ainbox" in html

    def test_counts_are_shown_per_entry(self, archive):
        """AC #1: per-label counts, not just names."""
        html = self._nav(archive)
        assert '<span class="ownmail-sidebar-badge">5</span>' in html  # role:inbox
        assert '<span class="ownmail-sidebar-badge">4</span>' in html  # label Work

    def test_clicking_a_user_label_searches_its_raw_name(self, archive):
        """AC #2: the link is the label: syntax a user could have typed."""
        html = self._nav(archive)
        assert "q=label%3A%22Work%22" in html

    def test_labels_that_have_a_role_are_not_listed_twice(self, archive):
        """INBOX is covered by the Inbox role entry, so it isn't a user label."""
        html = self._nav(archive)
        assert "q=label%3A%22INBOX%22" not in html
        assert "q=label%3A%22%5BGmail%5D%2FSent+Mail%22" not in html

    def test_a_label_named_like_a_folder_stays_a_user_label(self, archive):
        """TASK-26: only labels the database calls system leave this section."""
        archive.db.get_label_counts.return_value = {"Archive": 2, "Archive/Example": 1}
        archive.db.get_system_labels.return_value = set()
        html = self._nav(archive)
        assert "q=label%3A%22Archive%22" in html
        assert "q=label%3A%22Archive%2FExample%22" in html

    def test_user_labels_are_sorted_case_insensitively(self, archive):
        """Frequency order would reshuffle the sidebar on every sync."""
        archive.db.get_label_counts.return_value = {"zebra": 1, "Apple": 1, "banana": 1}
        archive.db.get_role_counts.return_value = {}
        html = self._nav(archive)
        assert [m for m in ("Apple", "banana", "zebra") if m in html] == ["Apple", "banana", "zebra"]
        assert html.index("Apple") < html.index("banana") < html.index("zebra")

    def test_roles_with_no_mail_are_omitted(self, archive):
        html = self._nav(archive)
        assert "q=role%3Adrafts" not in html

    def test_old_server_trash_and_spam_are_not_offered(self, archive):
        """TASK-274: the only Trash is the one for mail deleted in ownmail."""
        archive.db.get_label_counts.return_value = {"Work": 4, "TRASH": 7, "Junk": 2}
        archive.db.get_role_counts.return_value = {"sent": 3, "trash": 7, "spam": 2}
        archive.db.get_system_labels.return_value = {"TRASH", "Junk"}
        nav = html.fromstring(self._nav(archive)).xpath("//nav//span[@class='ownmail-sidebar-label']/text()")
        assert nav == ["All Mail", "Active", "Sent", "Trash", "Work", "Settings", "Search help"]

    def test_all_mail_role_is_not_offered(self, archive):
        """It would duplicate the All Mail nav entry above it."""
        archive.db.get_role_counts.return_value = {"all": 900}
        html = self._nav(archive)
        assert "q=role%3Aall" not in html

    def test_ephemeral_label_is_not_offered(self, archive):
        """Searching label:UNREAD is a deliberate error, so don't link to it."""
        archive.db.get_label_counts.return_value = {"UNREAD": 12, "Work": 1}
        html = self._nav(archive)
        assert "UNREAD" not in html

    def test_stale_state_label_is_not_offered(self, archive):
        """A stored INBOX is a capture-time snapshot, not a place to browse."""
        archive.db.get_label_counts.return_value = {"INBOX": 5, "DRAFT": 2, "Work": 1}
        archive.db.get_role_counts.return_value = {}
        html = self._nav(archive)
        assert "INBOX" not in html
        assert "DRAFT" not in html
        assert "Work" in html

    def test_labels_section_is_hidden_when_there_are_none(self, archive):
        """No heading over an empty list."""
        archive.db.get_label_counts.return_value = {}
        archive.db.get_role_counts.return_value = {}
        html = self._nav(archive)
        assert "ownmail-sidebar-heading" not in html

    def test_active_entry_is_highlighted(self, archive):
        """The row matching the current search should read as selected."""
        html = self._nav(archive, "/search?q=role%3Asent&sort=date_desc")
        active = [line for line in html.splitlines() if "active" in line]
        assert any("q=role%3Asent" in line for line in active)
        assert not any("q=role%3Ainbox" in line for line in active)

    def test_all_mail_is_active_only_without_a_query(self, archive):
        """An unfiltered search is All Mail; a filtered one isn't."""
        unfiltered = self._nav(archive, "/search")
        filtered = self._nav(archive, "/search?q=role%3Asent")
        assert '<a href="/" class="active"' in unfiltered
        assert '<a href="/" class="active"' not in filtered

    def test_large_counts_are_abbreviated(self, archive):
        """A 43,127-email inbox has to fit a 140px column."""
        archive.db.get_role_counts.return_value = {"inbox": 43127}
        archive.db.get_label_counts.return_value = {"Work": 1000}
        html = self._nav(archive)
        assert "43.1k" in html
        assert ">1k<" in html

    def test_unreadable_database_degrades_to_no_labels(self, archive, capsys):
        """Losing the sidebar must not take the page down with it."""
        archive.db.get_label_counts.side_effect = sqlite3.OperationalError("database is locked")
        app = create_test_app(archive, verbose=True)
        with app.test_client() as client:
            response = client.get("/search")
        assert response.status_code == 200
        assert "Label sidebar unavailable" in capsys.readouterr().out

    def test_sidebar_renders_on_every_page(self, archive):
        """It lives in base.html, so help and settings get it too."""
        for path in ("/help", "/settings", "/trash"):
            assert ">Inbox<" in self._nav(archive, path)
