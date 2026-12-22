"""Messages whose charset name Python rejects are read as if they declared none."""

import email
import json
import sqlite3

import pytest

from ownmail.archive import EmailArchive
from ownmail.message_content import _inline_content_type, decode_header
from ownmail.parser import MESSAGE_POLICY, EmailParser, extract_attachment_filename
from ownmail.read_json import read_message_json
from tests.conftest import create_test_app
from tests.test_live_sync import MailServer, message, sync

BODY = "한국어 본문입니다"
WORD = "7ZWc6rWt"  # 한국 in UTF-8 and base64

NAMES = {
    "null": b"a\0b",
    "control": b"a\x01b",
    "long": b"x" * 5000,
    "non-ascii": "문자".encode(),
    "raw-bytes": b"\xff\xfe",
    "base64": b"base64_codec",
    "zlib": b"zlib",
    "rot13": b"rot13",
    "idna": b"idna",
    "undefined": b"undefined",
}
every_name = pytest.mark.parametrize("name", NAMES.values(), ids=NAMES)

MESSAGE = """\
From: =?NAME?B?WORD?= <alice@example.com>
To: bob@example.com
Subject: =?NAME?B?WORD?=
Date: Mon, 1 Jan 2024 00:00:00 +0000
Message-ID: <synthetic@example.com>
MIME-Version: 1.0
Content-Type: multipart/mixed; boundary=B

--B
Content-Type: TYPE; charset="NAME"

BODY
--B
Content-Type: application/octet-stream
Content-Disposition: attachment; filename*=NAME''note.txt

x
--B--
"""


def fill(template: str, name: bytes, **values: str) -> bytes:
    for key, value in {"WORD": WORD, "BODY": BODY, **values}.items():
        template = template.replace(key, value)
    return template.encode().replace(b"NAME", name)


def parse(raw: bytes):
    return email.message_from_bytes(raw, policy=MESSAGE_POLICY)


@every_name
@pytest.mark.parametrize("content_type", ["text/plain", "text/html"])
def test_message_is_displayed_indexed_and_returned_as_json(tmp_path, name, content_type):
    source = tmp_path / "source.eml"
    source.write_bytes(fill(MESSAGE, name, TYPE=content_type))
    archive = EmailArchive(tmp_path / "archive")

    assert archive.import_email(source, account="alice@example.com") == "imported"
    ((email_id, _, subject, sender, *_),) = archive.search("본문입니다 note")
    assert (subject, sender) == ("한국", "한국 <alice@example.com>")

    fields = json.loads(read_message_json(archive, email_id).encode())
    assert fields["body"].strip() == BODY
    assert fields["attachment_names"] == ["note.txt"]

    with create_test_app(archive).test_client() as client:
        page = client.get(f"/email/{email_id}")
    assert page.status_code == 200
    assert BODY in page.text
    assert "note.txt" in page.text


@every_name
def test_display_header_ignores_the_name(name):
    assert decode_header(f"=?{name.decode('utf-8', 'surrogateescape')}?B?{WORD}?=") == "한국"


@every_name
def test_raw_header_is_recovered_when_the_body_declares_the_name(name):
    raw = fill('Subject: 한국\r\nContent-Type: text/plain; charset="NAME"\r\n\r\nBODY', name)
    assert EmailParser.parse_file(content=raw)["subject"] == "한국"
    assert EmailParser._extract_raw_header(raw, "Subject", name.decode("latin-1")) == "한국"


@every_name
@pytest.mark.parametrize(
    "headers",
    [
        "Content-Disposition: attachment; filename*=NAME''%C7%D1%B1%B9",  # EUC-KR
        'Content-Disposition: attachment; filename="=?NAME?B?WORD?="',
        'Content-Disposition: attachment; filename*0="=?NAME?B?WORD?="',
    ],
    ids=["rfc2231", "encoded-word", "numbered-encoded-word"],
)
def test_attachment_name_is_read(name, headers):
    assert extract_attachment_filename(parse(fill(headers + "\r\n\r\nx", name))) == "한국"


@every_name
def test_attachment_name_is_read_from_the_content_type(name):
    raw = fill("Content-Type: application/pdf; name*=NAME''note.pdf\r\n\r\nx", name)
    assert extract_attachment_filename(parse(raw)) == "note.pdf"


BOUNDARY_MESSAGE = (
    "From: alice@example.com\r\nSubject: Hello\r\nDate: Mon, 1 Jan 2024 00:00:00 +0000\r\n"
    "Content-Type: multipart/mixed; boundary*=NAME''xyz\r\n\r\n"
    "--xyz\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nBODY\r\n--xyz--\r\n"
)


def assert_stored_and_searchable(archive):
    ((_, filename, subject, *_),) = archive.search("본문입니다")
    assert subject == "Hello"
    assert "2024/01/" in filename


# Python decodes the boundary while it parses, so a failure loses the whole message.
@every_name
def test_import_and_scan_keep_a_message_whose_boundary_uses_the_name(tmp_path, name):
    source = tmp_path / "source.eml"
    source.write_bytes(fill(BOUNDARY_MESSAGE, name))
    archive = EmailArchive(tmp_path / "archive")

    assert archive.import_email(source) == "imported"
    assert_stored_and_searchable(archive)

    with sqlite3.connect(archive.db.db_path) as conn:
        conn.execute("DELETE FROM emails")
    assert archive.scan_archive()["imported_count"] == 1
    assert_stored_and_searchable(archive)


@pytest.mark.parametrize("filters", [{}, {"since": "2024-01-01", "until": "2024-01-02"}])
def test_active_mail_capture_keeps_a_message_whose_boundary_uses_the_name(tmp_path, filters):
    archive = EmailArchive(tmp_path / "archive")
    server = MailServer([message("1", state="eligible", raw=fill(BOUNDARY_MESSAGE, NAMES["null"]))])

    result = sync(archive, server, **filters)

    assert (result["success_count"], result["error_count"]) == (1, 0)
    assert_stored_and_searchable(archive)


# idna is left out: Python accepts it as a text encoding for the response header.
@pytest.mark.parametrize("name", [name for name in NAMES.values() if name != b"idna"])
@pytest.mark.parametrize("parameter", ['charset="NAME"', "charset*=NAME''base64_codec"], ids=["plain", "rfc2231"])
def test_text_attachment_opens_as_utf8(name, parameter):
    part = parse(fill(f"Content-Type: text/plain; {parameter}\r\n\r\nBODY", name))
    assert _inline_content_type(part) == "text/plain; charset=utf-8"
