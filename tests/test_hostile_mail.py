"""Crafted messages stay readable and take bounded time and space."""

import base64
import email
import time
from email.message import EmailMessage
from html import escape as html_escape
from unittest.mock import MagicMock

import pytest
from lxml import html

from ownmail import message_content, web
from ownmail.message_content import (
    MAX_MIME_DEPTH,
    SRCSET_URL_RE,
    _attachment_bytes,
    _attachment_parts,
    _css_has_remote_urls,
    _inline_cid_images,
    _message_body,
)
from ownmail.parser import (
    MAX_MIME_PARTS,
    MAX_PARSED_HEADER_LENGTH,
    MESSAGE_POLICY,
    EmailParser,
    parse_message,
)
from ownmail.web import MAX_QUOTE_DEPTH, MAX_STYLED_LENGTH, _linkify, parse_recipients
from tests import test_reader_spacing
from tests.conftest import create_test_app, mock_archive_db
from tests.conftest import message_content as displayed_message

spacing_sanitizer = test_reader_spacing.spacing_sanitizer

# Linear work on these inputs takes milliseconds and quadratic work takes far
# longer than this, so a slow test machine does not matter.
GENEROUS_SECONDS = 4


@pytest.fixture
def bounded_time():
    start = time.perf_counter()
    yield
    assert time.perf_counter() - start < GENEROUS_SECONDS


def image_message(content_type, markup='<p>Text</p><img src="cid:one">', content_id="one"):
    return email.message_from_bytes(
        b"Content-Type: multipart/related; boundary=b\r\n\r\n"
        b"--b\r\nContent-Type: text/html\r\n\r\n" + markup.encode() + b"\r\n"
        b"--b\r\nContent-Type: " + content_type.encode() + b"\r\nContent-ID: <" + content_id.encode() + b">\r\n"
        b"Content-Transfer-Encoding: base64\r\n\r\n" + base64.b64encode(b"pixels") + b"\r\n--b--\r\n",
        policy=MESSAGE_POLICY,
    )


@pytest.mark.parametrize(
    ("declared", "served"),
    [("image/png", "image/png"), ("image/jpg", "image/jpeg"), ("image/cid:one", None), ("image/svg+xml", None)],
)
def test_only_safe_image_types_are_inlined(declared, served):
    images = _message_body(image_message(declared))["cid_images"]
    expected = {"one": f"data:{served};base64,{base64.b64encode(b'pixels').decode()}"} if served else {}
    assert images == expected


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        ('<img src="cid:a">', '<img src="data:A">'),
        ("<img src='cid:a'><img src=cid:a>", "<img src='data:A'><img src=data:A>"),
        ('<img src="cid:a10">', '<img src="cid:a10">'),
        ('<img src="cid:photo(1)">', '<img src="data:P">'),
        ('<img srcset="cid:a, cid:nested 2x">', '<img srcset="data:A, data:cid:a 2x">'),
        ('<td style="background:url(cid:a);color:red">', '<td style="background:url(data:A);color:red">'),
        ('<td style="background:url(&quot;cid:a&quot;)">', '<td style="background:url(&quot;data:A&quot;)">'),
        # Inserted data is not searched for further references.
        ('<img src="cid:nested">', '<img src="data:cid:a">'),
    ],
)
def test_cid_references_are_replaced_once(markup, expected):
    images = {"nested": "data:cid:a", "a": "data:A", "photo(1)": "data:P"}
    assert _inline_cid_images(markup, images) == expected


def test_reader_and_print_leave_out_images_over_the_limit(monkeypatch, tmp_path):
    uri = "data:image/png;base64," + base64.b64encode(b"pixels").decode()
    monkeypatch.setattr(message_content, "MAX_INLINE_IMAGE_LENGTH", 2 * len(uri))
    markup = "<p>Still readable</p>" + '<img src="cid:one">' * 5
    (tmp_path / "m.eml").write_bytes(image_message("image/png", markup).as_bytes())
    archive = MagicMock()
    archive.archive_dir = tmp_path
    archive.db = mock_archive_db()
    archive.db.get_email_by_id.return_value = ("m", "m.eml", None, None, None, None)
    client = create_test_app(archive).test_client()
    reader = html.tostring(displayed_message(client.get("/email/m").get_data(as_text=True)), encoding="unicode")
    for page in (reader, client.get("/print/m").get_data(as_text=True)):
        assert "Still readable" in page
        assert page.count(uri) == 2


@pytest.mark.usefixtures("bounded_time")
@pytest.mark.parametrize("text", ["a" * 100_000, "a@1." * 25_000])
def test_long_lines_are_linkified_in_linear_time(text):
    assert "a" in _linkify(text)


@pytest.mark.usefixtures("bounded_time")
@pytest.mark.parametrize(
    "text",
    [
        ">" * 1_000_000,
        "".join(f"{'>' * depth}\n" for depth in range(1, 800)),
        f"{'>' * MAX_QUOTE_DEPTH}\n\n" * 20_000,
        "\n" * 5_000_000,
        "a@x.test " * 200_000,
        "a@x.test " * 400_000,
    ],
    ids=["one-line", "deeper-each-line", "open-and-close", "empty-lines", "links", "more-links"],
)
def test_plain_text_makes_a_page_of_limited_size(text):
    # Escaping ">" makes it four times as long.
    assert len(_linkify(text)) < MAX_STYLED_LENGTH + 4 * len(text) + 1000


def test_deep_quotes_join_the_last_level():
    linked = _linkify(f"{'>' * MAX_QUOTE_DEPTH} first\n{'>' * 500} second\nafter")
    page = html.fragment_fromstring(linked, create_parent=True)
    assert len(page.xpath("//*[@class='ownmail-quote-level']")) == MAX_QUOTE_DEPTH
    assert [text.strip() for text in page.xpath("//text()")] == ["first", "second", "after"]


def test_text_over_the_styling_limit_is_kept_outside_the_quote(monkeypatch):
    monkeypatch.setattr(web, "MAX_STYLED_LENGTH", 1000)
    lines = [f">> line {number} <b>" for number in range(40)]
    page = html.fragment_fromstring(_linkify("\n".join(lines)), create_parent=True)
    assert [word for word in page.text_content().split() if word.isdigit()] == [str(number) for number in range(40)]
    assert not page.xpath("//b")
    assert page[-1].text.endswith("\n>> line 39 <b>")


def test_addresses_next_to_punctuation_still_become_links():
    linked = _linkify("Write to <jane.doe+list@mail.example.com>, or (bob@example.com).")
    assert 'href="mailto:jane.doe+list@mail.example.com"' in linked
    assert 'href="mailto:bob@example.com"' in linked


@pytest.mark.usefixtures("bounded_time")
def test_remote_content_patterns_take_linear_time():
    assert not any(SRCSET_URL_RE.findall("," * 100_000))
    assert not _css_has_remote_urls("/*" * 200_000)


@pytest.mark.usefixtures("bounded_time")
def test_nested_image_sets_are_read_in_linear_time(spacing_sanitizer):
    nested = "image-set(linear-gradient(" * 50_000 + "image-set(var(--a)"
    clean, _, _ = spacing_sanitizer.sanitize(f'<p style="background:{nested}">Text</p>')
    assert "Text" in clean
    assert "var(--a)" not in clean


@pytest.mark.usefixtures("bounded_time")
def test_long_select_is_replaced_in_linear_time(spacing_sanitizer):
    # Hidden options leave no lines to lay out, so nearly all the time is spent on the list itself.
    options = "<option hidden>One</option>" * 20_000 + "<option>Two</option>"
    clean, _, _ = spacing_sanitizer.sanitize(f"<select>{options}</select>")
    assert '<span style="display: block">Two</span>' in clean


@pytest.mark.usefixtures("bounded_time")
@pytest.mark.parametrize("filler", ["\n", "1", "1 ", "\n1 ", "\n1\n"])
def test_pdf_objects_are_searched_in_linear_time(filler):
    contents = "%PDF-1.7\n1" + filler * (400_000 // len(filler))
    EmailParser.parse_file(content=f"Content-Type: application/pdf\n\n{contents}".encode())


@pytest.mark.usefixtures("bounded_time")
@pytest.mark.parametrize("tag", ["title", "style"])
def test_hidden_elements_are_left_out_in_linear_time(tag):
    assert EmailParser._strip_html("<div>" + f"<{tag}>x</{tag}>y" * 80_000) == "y" * 80_000


@pytest.mark.usefixtures("bounded_time")
def test_huge_authentication_results_are_not_read():
    results = "mx.example.net; dmarc=pass header.from=example.com"
    msg = email.message_from_string(f"Authentication-Results: {results}{'; ' * 10_000_000}\n\n", policy=MESSAGE_POLICY)
    assert not web._passed_dmarc(msg, "sender@example.com")


def test_unclosed_css_comment_hides_the_rest():
    assert not _css_has_remote_urls("a{} /* url(https://t.test/x.png)")


@pytest.mark.usefixtures("bounded_time")
@pytest.mark.parametrize("markup", ["<", "<style>", "<script"])
def test_html_that_lxml_rejects_is_stripped_in_linear_time(markup):
    EmailParser._strip_html("<!--" + markup * (200_000 // len(markup)))


@pytest.mark.usefixtures("bounded_time", "html_reader")
@pytest.mark.parametrize(
    "markup",
    [
        '<img alt="' + "word " * 200_000 + '">',
        'a<img alt="b">' * 50_000,
        "<img " + "alt=" * 100_000 + ">",
        "<img" + " alt=\"x' alt" * 50_000,
        "<img" + " " * 200_000,
    ],
    ids=["long", "many", "repeated", "unclosed", "spaces"],
)
def test_image_alt_text_is_read_in_linear_time(markup):
    EmailParser._extract_html_text(f"<p>{markup}</p>")


@pytest.mark.usefixtures("bounded_time")
@pytest.mark.parametrize("filler", ['"', ",", "\\", ".", "a ", " =?x?q?"])
def test_long_headers_are_read_in_linear_time(filler):
    value = (filler * 60_000)[:60_000]
    raw = f"Subject: Hello\r\nFrom: {value} a@example.com\r\nTo: {value} b@example.com\r\n\r\nBody\r\n".encode()
    parsed = EmailParser.parse_file(content=raw)
    assert parsed["subject"] == "Hello"
    assert parsed["sender"].endswith("a@example.com")
    assert parsed["recipients"].endswith("b@example.com")
    assert "Body" in parsed["body"]
    assert parse_recipients(parsed["recipients"])


def test_every_recipient_of_a_large_list_is_kept():
    people = [(f"Doe, Jane {number}", f"jane{number}@example.com") for number in range(700)]
    people.append(("김철수", "kim@example.com"))
    encoded = "=?utf-8?B?" + base64.b64encode("김철수".encode()).decode() + "?="
    to = ",\r\n ".join([*(f'"{name}" <{address}>' for name, address in people[:-1]), f"{encoded} <kim@example.com>"])
    assert len(to) > MAX_PARSED_HEADER_LENGTH
    parsed = EmailParser.parse_file(content=f"To: {to}\r\n\r\nBody\r\n".encode())
    assert [(entry["name"], entry["email"]) for entry in parse_recipients(parsed["recipients"])] == people


def nested_messages(levels, header=b""):
    return (header + b"Content-Type: message/rfc822\r\n\r\n") * levels + b"Subject: Inner\r\n\r\nInner text\r\n"


@pytest.mark.usefixtures("bounded_time")
def test_deeply_nested_messages_are_shown_down_to_the_limit():
    raw = b"Subject: Outer\r\n" + nested_messages(600)
    body = _message_body(email.message_from_bytes(raw, policy=MESSAGE_POLICY))["body"]
    assert body.count("-" * 60) == MAX_MIME_DEPTH + 1


def test_forwards_within_the_limit_show_the_innermost_text():
    message = email.message_from_bytes(nested_messages(10), policy=MESSAGE_POLICY)
    assert "Inner text" in _message_body(message)["body"]


def test_deeply_nested_attachments_are_listed_and_keep_their_contents():
    header = b"Content-Disposition: attachment\r\n"
    message = email.message_from_bytes(nested_messages(600, header), policy=MESSAGE_POLICY)
    attachments = _message_body(message)["attachments"]
    parts = _attachment_parts(message, None)
    assert len(attachments) == len(parts) == MAX_MIME_DEPTH + 1
    assert _attachment_bytes(parts[0]) == nested_messages(599, header)


@pytest.fixture
def open_message(tmp_path):
    """Return a function that opens a raw message in the reader and on the Print page."""

    def open_pages(raw):
        (tmp_path / "m.eml").write_bytes(raw)
        archive = MagicMock()
        archive.archive_dir = tmp_path
        archive.db = mock_archive_db()
        archive.db.get_email_by_id.return_value = ("m", "m.eml", None, None, None, None)
        client = create_test_app(archive).test_client()
        responses = [client.get("/email/m"), client.get("/print/m")]
        assert [response.status_code for response in responses] == [200, 200]
        return [response.get_data(as_text=True) for response in responses]

    return open_pages


def nested_multiparts(levels):
    opening = b"Content-Type: multipart/mixed; boundary=b%d\r\n\r\n--b%d\r\n"
    text = b"Content-Type: text/plain\r\n\r\nVisible text\r\n--b0\r\n"
    return opening % (0, 0) + text + b"".join(opening % (n, n) for n in range(1, levels)) + b"\r\nInner text\r\n"


@pytest.mark.usefixtures("bounded_time")
@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        (nested_multiparts(1200), "Visible text"),
        (b"Content-Type: message/rfc822\r\n\r\n" + nested_messages(1199, b"Subject: Forwarded\r\n"), "Forwarded"),
    ],
    ids=["multiparts", "messages"],
)
def test_message_nested_past_python_limits_opens_with_a_note(open_message, raw, shown):
    for page in open_message(b"From: a@example.com\r\n" + raw):
        assert shown in page
        assert "some were left out" in page


@pytest.mark.parametrize("for_reading", [False, True])
def test_message_nested_past_python_limits_is_indexed_and_read(for_reading):
    parsed = EmailParser.parse_file(content=b"Subject: Deep\r\n" + nested_multiparts(1200), for_reading=for_reading)
    assert parsed["subject"] == "Deep"
    assert "Visible text" in parsed["body"]


def many_parts(count, last=b""):
    return (
        b"Content-Type: multipart/mixed; boundary=b\r\n\r\n--b\r\n\r\nFirst text\r\n"
        + b"--b\r\n\r\n\r\n" * (count - 1)
        + last
        + b"--b--\r\n"
    )


def test_parsing_stops_at_the_part_limit(open_message):
    raw = many_parts(50_000)
    message = parse_message(raw)
    assert sum(1 for _ in message.walk()) == MAX_MIME_PARTS
    for page in open_message(raw):
        assert "First text" in page
        assert "some were left out" in page
    for for_reading in (False, True):
        assert "First text" in EmailParser.parse_file(content=raw, for_reading=for_reading)["body"]


def test_attached_message_at_the_part_limit_is_listed_without_contents():
    last = b"--b\r\nContent-Type: message/rfc822\r\nContent-Disposition: attachment; filename=f.eml\r\n\r\nA: b\r\n\r\n"
    message = parse_message(many_parts(MAX_MIME_PARTS - 2, last))
    content = _message_body(message)
    assert [attachment["filename"] for attachment in content["attachments"]] == ["f.eml"]
    assert _attachment_bytes(_attachment_parts(message, None)[0]) == b""
    assert content["has_omitted_parts"]


def test_message_within_the_limits_has_no_note(open_message):
    for page in open_message(many_parts(200, b"--b\r\n" + nested_messages(10))):
        assert "Inner text" in page
        assert "left out" not in page


def test_deeply_nested_html_becomes_text_without_a_worker_restart(spacing_sanitizer):
    markup = "<div>" * 5000 + "Text"
    worker = spacing_sanitizer._process
    assert spacing_sanitizer.sanitize(markup)[0] == html_escape(markup)
    assert spacing_sanitizer._process is worker
    assert "<p>Next</p>" in spacing_sanitizer.sanitize("<p>Next</p>")[0]


def test_html_nested_as_deep_as_browsers_allow_is_sanitized(spacing_sanitizer):
    clean = spacing_sanitizer.sanitize("<div>" * 512 + "Text")[0]
    assert clean.count("<div>") == 512


@pytest.mark.usefixtures("bounded_time")
@pytest.mark.parametrize(
    "markup",
    [
        f'<p style="font-family: a{" " * 200_000}b">Text</p>',
        f"<style>p {{ font-family: a{' ' * 200_000}b }}</style><p>Text</p>",
        f'<p style="{"url(javascript:" * 50_000}">Text</p>',
        f'<p style="{"expression(" * 50_000}">Text</p>',
    ],
    ids=["inline-font", "stylesheet-font", "javascript-url", "expression"],
)
def test_long_styles_are_sanitized_in_linear_time(spacing_sanitizer, markup):
    clean = spacing_sanitizer.sanitize(markup)[0]
    assert "Text</p>" in clean
    assert "javascript:" not in clean


def test_part_order_matches_the_standard_walk():
    message = EmailMessage()
    message.set_content("Plain")
    message.add_alternative("<p>Rich</p>", subtype="html")
    message.add_attachment(b"1", maintype="application", subtype="zip", filename="one.zip")
    message.add_attachment(b"2", maintype="application", subtype="zip", filename="two.zip")
    assert list(message_content._message_parts(message)) == list(message.walk())
