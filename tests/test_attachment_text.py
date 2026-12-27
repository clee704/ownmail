"""Words inside attachments are searchable, and a bad attachment costs only its own text."""

import base64
import email
import importlib.util
import io
import json
import os
import random
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import zipfile
from email.message import EmailMessage
from unittest.mock import MagicMock

import pytest
from lxml import html

from ownmail import attachment_text, attachment_worker, commands
from ownmail.archive import EmailArchive
from ownmail.attachment_text import (
    DAMAGED,
    ENCRYPTED,
    HTML,
    NOT_READ,
    OFFICE,
    PACKAGE,
    PDF,
    TEXT,
    TOO_LARGE,
    TOO_SLOW,
    AttachmentReader,
    kind_of,
)
from ownmail.message_content import _message_body
from ownmail.parser import MESSAGE_POLICY, EmailParser, _decode_body
from tests.conftest import create_test_app
from tests.test_live_sync import MailServer, sync
from tests.test_live_sync import message as live_message

needs_pypdf = pytest.mark.skipif(importlib.util.find_spec("pypdf") is None, reason="needs ownmail[pdf-search]")
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
TYPES = "[Content_Types].xml"


def office(**parts):
    """An Office file. A part's name uses __ for a slash."""
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(TYPES, "<Types/>")
        for name, content in parts.items():
            archive.writestr(name.replace("__", "/") + ".xml", content)
    return stream.getvalue()


def docx(body):
    return office(word__document=f'<w:document xmlns:w="urn:w"><w:body>{body}</w:body></w:document>')


def pdf(*pages):
    """A PDF with one line of text on each page."""
    objects = ["<</Type/Catalog/Pages 2 0 R>>", None, "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    kids = []
    for text in pages:
        content = f"BT /F1 12 Tf 72 700 Td ({text}) Tj ET"
        kids.append(f"{len(objects) + 1} 0 R")
        objects.append(
            f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Resources<</Font<</F1 3 0 R>>>>"
            f"/Contents {len(objects) + 2} 0 R>>"
        )
        objects.append(f"<</Length {len(content)}>>stream\n{content}\nendstream")
    objects[1] = f"<</Type/Pages/Count {len(kids)}/Kids[{' '.join(kids)}]>>"
    data, offsets = b"%PDF-1.4\n", []
    for number, content in enumerate(objects, 1):
        offsets.append(len(data))
        data += f"{number} 0 obj\n{content}\nendobj\n".encode()
    table = "".join(f"{offset:010} 00000 n \n" for offset in offsets)
    trailer = f"trailer<</Size {len(objects) + 1}/Root 1 0 R>>\nstartxref\n{len(data)}\n%%EOF"
    return data + f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n{table}{trailer}".encode()


def encrypted_pdf(password):
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf("quokka"))))
    writer.encrypt(password, "owner", algorithm="AES-256")
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()


def message(*attachments, body="See the attached file.", subject="Report"):
    """A message with (contents, file name, type) attachments."""
    mail = EmailMessage()
    mail["Subject"] = subject
    mail["From"] = "sender@example.com"
    mail["Date"] = "Mon, 05 Oct 2026 10:00:00 +0000"
    mail.set_content(body)
    for data, name, content_type in attachments:
        maintype, subtype = content_type.split("/")
        mail.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    return mail.as_bytes()


BINARY = "application/octet-stream"
# A worker that has told the reader that it is reading
STARTED = """import os, signal, time; print('{"started": 0}', flush=True); """


@pytest.fixture
def archive(tmp_path):
    return EmailArchive(tmp_path / "archive")


@pytest.fixture
def add(archive, tmp_path):
    def add(raw, name="mail.eml"):
        path = tmp_path / name
        path.write_bytes(raw)
        archive.import_path(path)

    return add


def found(archive, query):
    return len(archive.search(query))


def read(kind, data, characters=1000, seconds=10):
    """Run the worker's code in this process, where tests can change its limits."""
    replies = []
    request = {"kind": kind, "charset": None, "characters": characters, "seconds": seconds}
    attachment_worker.answer(request, data, replies.append)
    return "".join(reply["text"] for reply in replies[:-1]), replies[-1]["reason"]


SUPPORTED = {
    "word": (docx("<w:p><w:r><w:t>quokka</w:t></w:r></w:p>"), "a.docx"),
    "excel": (office(xl__sharedStrings="<sst><si><t>quokka</t></si></sst>"), "a.xlsx"),
    "powerpoint": (
        office(ppt__slides__slide1="<p:sld xmlns:p='u:p' xmlns:a='u:a'><a:t>quokka</a:t></p:sld>"),
        "a.pptx",
    ),
    "html": (b"<p>quokka</p>", "a.html"),
    "text": (b"name,animal\n1,quokka\n", "a.csv"),
    "utf-16": ("quokka".encode("utf-16"), "a.txt"),
    "word without a name": (docx("<w:p><w:t>quokka</w:t></w:p>"), "file"),
    "pdf": (pdf("first", "quokka"), "a.pdf"),
}


@pytest.mark.parametrize("case", [pytest.param(case, marks=needs_pypdf if case == "pdf" else ()) for case in SUPPORTED])
def test_a_word_only_inside_an_attachment_finds_its_message(archive, add, capsys, case):
    data, name = SUPPORTED[case]
    add(message((data, name, BINARY)))

    results = archive.search("quokka")
    assert [(result[2], result[5].strip()) for result in results] == [("Report", "See the attached file.")]
    assert not found(archive, "attachment:quokka")
    assert "Attachments" not in capsys.readouterr().out


def test_an_attached_page_beside_a_body_is_searchable(archive, add):
    add(message((b"<p>quokka</p>", "a.html", "text/html")))
    assert found(archive, "quokka")


def test_a_message_that_is_only_a_file_is_searchable(archive, add):
    mail = EmailMessage()
    mail["Subject"] = "Scan"
    mail["Date"] = "Mon, 05 Oct 2026 10:00:00 +0000"
    mail.set_content(SUPPORTED["word"][0], maintype="application", subtype="octet-stream", filename="a.docx")
    add(mail.as_bytes())
    assert found(archive, "quokka")


@pytest.mark.parametrize("content_type", ["text/plain", "text/html"])
@pytest.mark.parametrize("alone", [True, False], ids=["alone", "beside a part"])
@pytest.mark.parametrize("words", ["quokka", ""], ids=["text", "no text"])
def test_a_file_declared_as_text_is_indexed_by_its_contents(content_type, alone, words):
    data = base64.b64encode(docx(f"<w:p><w:t>{words}</w:t></w:p>")).decode()
    raw = (
        f"Content-Type: {content_type}\nContent-Transfer-Encoding: base64\n"
        f"Content-Disposition: attachment; filename=a.docx\n\n{data}\n"
    )
    if not alone:
        raw = f"Content-Type: multipart/mixed; boundary=b\n\n--b\n{raw}--b--\n"
    with AttachmentReader() as reader:
        parsed = EmailParser.parse_file(content=raw.encode(), read_attachment=reader.for_message("mail"))
    assert (parsed["body"].strip(), parsed["snippet"]) == (words, "")


def test_a_message_that_is_only_a_text_file_is_read_as_message_text():
    raw = b"Content-Type: text/csv\nContent-Disposition: attachment; filename=a.csv\n\nname,quokka"
    read_attachment = MagicMock()
    parsed = EmailParser.parse_file(content=raw, read_attachment=read_attachment)
    assert parsed["body"] == parsed["snippet"] == "name,quokka"
    assert parsed["attachments"] == "a.csv"
    read_attachment.assert_not_called()


def lone_file(content_type, data, disposition=None, uuencoded=False):
    """A message whose whole content is one file. Uuencoded data is given as its source."""
    headers = f"Subject: Scan\nDate: Mon, 05 Oct 2026 10:00:00 +0000\nContent-Type: {content_type}\n"
    if disposition:
        headers += f"Content-Disposition: {disposition}\n"
    if uuencoded:
        return f"{headers}Content-Transfer-Encoding: x-uuencode\n\n".encode() + data
    return f"{headers}Content-Transfer-Encoding: base64\n\n".encode() + base64.encodebytes(data)


NOISE = random.Random(1).randbytes(2000)  # As in compressed data
METADATA = b"Exif data " * 410

LONE_BINARY_FILES = {
    "named PDF": (lone_file("application/pdf", pdf("quokka"), "attachment; filename=scan.pdf"), "scan.pdf"),
    "name in the type": (lone_file('application/pdf; name="scan.pdf"', pdf("quokka")), "scan.pdf"),
    "PDF without a name": (lone_file("application/pdf", pdf("quokka")), "attachment"),
    "PDF declared as text": (lone_file("text/plain; name=scan.pdf", pdf("quokka")), "scan.pdf"),
    "PDF declared as HTML": (lone_file("text/html; name=scan.pdf", pdf("quokka")), "scan.pdf"),
    "PDF without a type": (
        lone_file("text/plain", pdf("quokka")).replace(b"Content-Type: text/plain\n", b""),
        "attachment",
    ),
    "PDF with other white space": (lone_file("text/plain; name=scan.pdf", b"%PDF-1.7\r 1\t0\n obj"), "scan.pdf"),
    "image": (lone_file("image/gif; name=scan.gif", b"GIF89a"), "scan.gif"),
    "image declared as text": (
        lone_file("text/plain; name=scan.jpg", b"\xff\xd8\xff\xe0\0\x10JFIF\0" + NOISE),
        "scan.jpg",
    ),
    "JPEG metadata": (lone_file("application/octet-stream", b"\xff\xd8\xff\xe1" + METADATA + NOISE), "attachment"),
    "PNG metadata": (lone_file("application/octet-stream", b"\x89PNG\r\n\x1a\n" + METADATA + NOISE), "attachment"),
    "encrypted data": (lone_file("application/octet-stream", NOISE[:300]), "attachment"),
    "data after a UTF-16 mark": (lone_file("application/octet-stream", b"\xff\xfe" + NOISE[:400]), "attachment"),
    "data declared as UTF-16": (lone_file("application/octet-stream; charset=utf-16", NOISE[:400]), "attachment"),
    "ZIP file": (lone_file("application/octet-stream", b"PK\x03\x04" + b"stored text " * 20), "attachment"),
    "broken base64": (lone_file("application/octet-stream; name=scan.jpg", b"") + b"/9j/4AAQSkZJR", "scan.jpg"),
    "broken base64 of a page": (lone_file("text/html; name=a.html", b"") + b"PHA+cXVva", "a.html"),
    "uuencode with an empty line": (
        lone_file("application/octet-stream; name=a.txt", b"begin 644 a.txt\n#0V%T\n\n#0V%T\nend\n", uuencoded=True),
        "a.txt",
    ),
    "uuencode without a begin line": (
        lone_file("application/octet-stream; name=a.txt", b"#0V%T\nend\n", uuencoded=True),
        "a.txt",
    ),
}
lone_binary_files = pytest.mark.parametrize("raw,name", LONE_BINARY_FILES.values(), ids=LONE_BINARY_FILES)


@lone_binary_files
def test_a_message_that_is_only_a_binary_file_has_an_attachment_and_no_message_text(raw, name):
    parsed = EmailParser.parse_file(content=raw)
    assert (parsed["attachments"], parsed["body"], parsed["snippet"]) == (name, "", "")
    read = EmailParser.parse_file(content=raw, for_reading=True)
    assert (read["attachment_names"], read["body"]) == ([name], "")


@lone_binary_files
def test_the_reader_opens_a_message_that_is_only_a_binary_file(archive, add, raw, name):
    add(raw)
    client = create_test_app(archive).test_client()
    page = html.fromstring(client.get(f"/email/{archive.search('subject:scan')[0][0]}").text)
    assert not page.xpath("string(//pre[@class='ownmail-email-body'])").strip()
    (link,) = page.xpath("//a[@class='ownmail-attachment-name']")
    assert link.text_content() == name
    contents = email.message_from_bytes(raw).get_payload(decode=True)
    assert client.get(link.get("href")).data == contents


def test_undecoded_base64_of_a_page_is_not_sent_to_the_worker():
    read_attachment = MagicMock(return_value="PHA+cXVva")
    raw = LONE_BINARY_FILES["broken base64 of a page"][0]
    assert EmailParser.parse_file(content=raw, read_attachment=read_attachment)["body"] == ""


def shown(raw):
    """The body in the web reader, and the number of files it lists."""
    content = _message_body(email.message_from_bytes(raw, policy=MESSAGE_POLICY))
    return content["body_html"] or content["body"], len(content["attachments"])


READABLE = {
    "form feed": ("application/octet-stream", b"Invoice 123\x0cquokka"),
    "escape": ("application/octet-stream", b"\x1b[1mquokka\x1b[0m"),
    "one NUL": ("text/plain", b"quokka\0"),
    "page with a NUL": ("text/html", b"<p>quokka</p>\0"),
    "end of file": ("text/plain", b"quokka\x0c\x1a"),
    "few control characters": ("text/plain", b"quokka \x01\x02\x03 note"),
    "field separators": ("text/plain", b"Subject\x1fAmount\nquokka\x1f12\n"),
    "all separators": ("text/plain", b"quokka\x1csep\x1drecord\x1e text\n" * 3),
    "lost characters": ("text/plain", "quokka \ufffd\ufffd\ufffd\ufffd".encode()),
    "PDF object in a sentence": ("text/plain", b"%PDF-1.7 is the header. Here is a quokka object: 1 0 obj."),
    "PDF header in text": ("text/plain", b"%PDF-1.7 is a header. quokka"),
    "PDF header in unknown data": ("application/octet-stream", b"Look for %PDF-1.7. quokka"),
    "UTF-16": ("text/plain; charset=utf-16", "quokka".encode("utf-16")),
    "UTF-16 mark": ("application/octet-stream", "quokka".encode("utf-16")),
    "long UTF-16": ("text/plain; charset=utf-16le", ("quokka " + "\U0001f600" * 3000).encode("utf-16le")),
    "long UTF-8": ("application/octet-stream", ("quokka " + "한국어" * 3000).encode()),
    "shift codes": ("application/octet-stream; charset=iso-2022-kr", ("quokka " + "한 " * 3000).encode("iso-2022-kr")),
    "ISO-2022-JP": ("application/octet-stream; charset=iso-2022-jp", "quokka 日本語".encode("iso-2022-jp")),
    "EUC-KR": ("application/octet-stream; charset=euc-kr", "quokka 한국어".encode("euc-kr")),
    "undeclared EUC-KR": ("application/octet-stream", "quokka 한국어 문장입니다".encode("euc-kr")),
    "Shift_JIS": ("application/octet-stream; charset=shift_jis", "quokka 日本語".encode("shift_jis")),
    "Latin-1": ("application/octet-stream", "quokka café".encode("latin-1")),
    "JSON": ("application/json", b'{"animal": "quokka"}'),
    "unknown type": ("x-unknown/x-data", b"quokka"),
}


@pytest.mark.parametrize("content_type,data", READABLE.values(), ids=READABLE)
@pytest.mark.parametrize("name", ["", "a.txt"])
def test_a_lone_part_with_readable_contents_is_message_text(content_type, data, name):
    raw = lone_file(content_type, data, f"attachment; filename={name}" if name else None)
    read_attachment = MagicMock()
    parsed = EmailParser.parse_file(content=raw, read_attachment=read_attachment)
    read_attachment.assert_not_called()
    assert parsed["attachments"] == name
    assert "quokka" in parsed["body"] and "quokka" in parsed["snippet"]
    body, files = shown(raw)
    assert "quokka" in body and files == bool(name)
    read = EmailParser.parse_file(content=raw, for_reading=True)
    assert "quokka" in read["body"] and read["attachment_names"] == ([name] if name else [])


@pytest.mark.parametrize("encoding", ["uuencode", "base64"])
@pytest.mark.parametrize("content_type", ["text/plain; name=a.txt", "application/octet-stream"])
def test_plain_text_with_a_wrong_transfer_encoding_is_readable(content_type, encoding):
    # Python returns base64 as it is if its number of base64 characters is impossible
    raw = f"Content-Type: {content_type}\nContent-Transfer-Encoding: {encoding}\n\nThe quokka is here so\n".encode()
    assert "quokka is here" in EmailParser.parse_file(content=raw)["body"]


@pytest.mark.parametrize("charset", ["idna", "undefined", "utf\0008"])
def test_a_stray_byte_and_a_charset_that_fails_do_not_hide_a_lone_file(charset):
    raw = f'Content-Type: text/plain; name=a.txt; charset="{charset}"\nContent-Transfer-Encoding: base64\n\n'.encode()
    parsed = EmailParser.parse_file(content=raw + b"SGVs\xffbG8h", for_reading=True)
    assert (parsed["body"], parsed["attachment_names"]) == ("Hello!", ["a.txt"])


def test_an_empty_lone_part_without_a_name_is_not_an_attachment():
    raw = lone_file("application/octet-stream", b"")
    assert EmailParser.parse_file(content=raw)["attachments"] == ""


def test_a_lone_page_is_judged_after_decoding_with_its_own_charset():
    page = '<meta charset="iso-2022-kr"><p>한국어 문장입니다</p>'.encode("iso-2022-kr")
    parsed = EmailParser.parse_file(content=lone_file("text/html; name=a.html", page))
    assert (parsed["attachments"], parsed["body"]) == ("a.html", "한국어 문장입니다")


def test_a_lone_file_with_a_malformed_name_is_an_attachment():
    raw = lone_file("text/csv", b"quokka", "inline; filename==?utf-8?Q?my=20report=2Ecsv?=")
    assert EmailParser.parse_file(content=raw)["attachments"] == "my report.csv"
    assert EmailParser.parse_file(content=raw, for_reading=True)["attachment_names"] == ["my report.csv"]
    assert shown(raw) == ("quokka", 1)


@pytest.mark.parametrize(
    "content_type,name",
    [("application/xhtml+xml", ""), ("application/xhtml+xml", "a.xhtml"), ("application/octet-stream", "a.html")],
)
def test_a_lone_page_is_read_as_html_whatever_its_type(content_type, name):
    page = (
        '<?xml version="1.0" encoding="UTF-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>Title</title>'
        "</head><body><noscript>Hidden</noscript><p>quokka</p></body></html>"
    )
    raw = lone_file(content_type, page.encode(), f"attachment; filename={name}" if name else None)
    parsed = EmailParser.parse_file(content=raw)
    assert (parsed["attachments"], parsed["body"], parsed["snippet"]) == (name, "quokka", "quokka")
    assert EmailParser.parse_file(content=raw, for_reading=True)["body"] == "quokka"
    content = _message_body(email.message_from_bytes(raw, policy=MESSAGE_POLICY))
    assert (content["body_html"], content["body"]) == (page, "")


@pytest.mark.parametrize(
    "content_type,source",
    [
        ("text/plain", "quokka"),
        ("text/html", "<p>quokka</p>"),
        ("text/calendar", "quokka"),
        ("invalid", "quokka"),
        ("multipart/mixed", "quokka"),
    ],
)
def test_a_message_without_a_file_has_no_attachment(content_type, source):
    raw = f"Content-Type: {content_type}\n\n{source}".encode()
    parsed = EmailParser.parse_file(content=raw)
    assert (parsed["attachments"], parsed["body"], parsed["snippet"]) == ("", "quokka", "quokka")
    assert shown(raw) == (source, 0)
    assert EmailParser.parse_file(content=raw, for_reading=True)["body"] == "quokka"


def test_an_attached_text_file_is_read_once_as_message_text():
    """It was indexed in full before attachments were read, so no limit applies to it."""
    read_attachment = MagicMock(return_value="quokka")
    raw = message((b"quokka", "a.txt", "text/plain"))
    assert EmailParser.parse_file(content=raw, read_attachment=read_attachment)["body"].count("quokka") == 1
    read_attachment.assert_not_called()


@pytest.mark.parametrize("raw_text", [b"%PDF-1.7 is a header. quokka", b"PK\x03\x04 [Content_Types].xml quokka"])
def test_a_text_attachment_that_looks_like_another_format_keeps_its_text(archive, add, raw_text):
    add(message((raw_text, "a.txt", "text/plain")))
    assert found(archive, "quokka")


def test_reading_a_message_leaves_attachment_contents_out():
    raw = message((b"name\nquokka\n", "a.csv", "text/csv"))
    assert "quokka" not in EmailParser.parse_file(content=raw, for_reading=True)["body"]


def _download(archive, *messages, progress=None):
    provider = MagicMock(account="reader@example.test", source_name="synthetic")
    provider.name = "imap"
    results = {str(number): (raw, [], None) for number, raw in enumerate(messages)}
    provider.get_new_message_ids.return_value = (list(results), "{}")
    provider.download_message.side_effect = lambda message_id: results[message_id][:2]
    provider.download_messages_batch.return_value = results
    archive.backup(provider, progress=progress)


def _import(archive, *messages):
    source = archive.archive_dir.parent / "mail"
    source.mkdir()
    for number, raw in enumerate(messages):
        (source / f"{number}.eml").write_bytes(raw)
    archive.import_path(source)


def _scan(archive, *messages):
    for number, raw in enumerate(messages):
        (archive.archive_dir / f"{number}.eml").write_bytes(raw)
    archive.scan_archive()


def _not_indexed(archive, messages):
    for number, raw in enumerate(messages):
        (archive.archive_dir / f"{number}.eml").write_bytes(raw)
        archive.db.mark_downloaded(str(number) * 24, str(number), f"{number}.eml")


def _rebuild(archive, *messages):
    _not_indexed(archive, messages)
    commands.cmd_rebuild(archive)


def _rebuild_file(archive, *messages, debug=False):
    _not_indexed(archive, messages)
    commands.cmd_rebuild(archive, file_path=archive.archive_dir / "0.eml", debug=debug)


@pytest.mark.parametrize("index", [_download, _import, _scan, _rebuild, _rebuild_file])
def test_every_way_of_indexing_reads_attachments_and_reports_a_bad_one(archive, capsys, index):
    index(archive, message((b"quokka", "a.csv", "text/csv"), (b"PK\x03\x04", "bad.docx", BINARY)))
    assert found(archive, "quokka")
    assert "bad.docx (damaged)" in capsys.readouterr().out


def _sync(state):
    def index(archive, raw):
        archive.config["sources"] = [{"name": "mail", "type": "gmail_api", "account": "reader@example.test"}]
        archive.config["sources"][0]["active_downloads"] = True
        sync(archive, MailServer([live_message(state=state, raw=raw)]))

    return index


@pytest.mark.parametrize(
    "index",
    [_download, _import, _scan, _rebuild, _rebuild_file, _sync("eligible"), _sync("active")],
    ids=["download", "import", "scan", "rebuild", "rebuild one file", "live sync", "Active cache"],
)
def test_every_way_of_indexing_finds_a_message_that_is_only_a_file(archive, index):
    index(archive, LONE_BINARY_FILES["named PDF"][0])
    for query in ("has:attachment", "attachment:scan.pdf"):
        assert [result[5] for result in archive.search(query)] == [""]
    assert not found(archive, "-has:attachment")


def test_debug_lists_every_unreadable_attachment_of_one_file(archive, capsys):
    _rebuild_file(archive, message(*[(b"PK\x03\x04", "bad.docx", BINARY)] * 12), debug=True)
    assert capsys.readouterr().out.count("bad.docx (damaged)") == 12


@pytest.mark.parametrize("index", [_download, _import, _scan, _rebuild])
def test_other_commands_can_write_while_an_attachment_is_read(archive, monkeypatch, index):
    """Reading can outlast the time that they wait, so earlier messages are committed first."""
    ask, writes = AttachmentReader._ask, []

    def write_meanwhile(self, request, data):
        with sqlite3.connect(archive.db.db_path, timeout=0) as conn:
            conn.execute("BEGIN IMMEDIATE")
            writes.append(1)
        return ask(self, request, data)

    monkeypatch.setattr(AttachmentReader, "_ask", write_meanwhile)
    index(archive, *(message((b"quokka", "a.csv", "text/csv"), subject=f"Report {number}") for number in range(2)))
    assert len(writes) == 2 and found(archive, "quokka") == 2


@pytest.fixture
def failing_commit(monkeypatch):
    """The commit before an attachment is read fails, and SQLite undoes the messages before it."""
    for_message = AttachmentReader.for_message

    def failing(self, name, commit):
        conn = commit.__self__

        def fail():
            if conn.in_transaction:
                conn.rollback()
                raise sqlite3.OperationalError("disk I/O error")

        return for_message(self, name, fail)

    monkeypatch.setattr(AttachmentReader, "for_message", failing)


@pytest.mark.parametrize("index", [_download, _import, _scan, _rebuild])
def test_a_failed_commit_ends_the_batch(archive, failing_commit, index):
    raw = [message((b"quokka", "a.csv", "text/csv"), subject=f"Report {number}") for number in range(3)]
    with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
        index(archive, *raw)
    assert found(archive, "report") == 0


def test_a_failed_commit_keeps_the_sync_state_of_a_download(archive, failing_commit, monkeypatch):
    raw = [message((b"quokka", "a.csv", "text/csv"), subject=f"Report {number}") for number in range(2)]
    progress = MagicMock()
    with pytest.raises(sqlite3.OperationalError):
        _download(archive, *raw, progress=progress)
    assert archive.db.get_sync_state("reader@example.test", "sync_state") is None
    progress.fail_exception.assert_called_once()

    monkeypatch.undo()
    _download(archive, *raw)
    assert archive.db.get_sync_state("reader@example.test", "sync_state") == "{}"
    assert found(archive, "quokka") == 2


def _import_again(archive):
    archive.import_path(archive.archive_dir.parent / "mail")


@pytest.mark.parametrize(
    ("index", "again"),
    [
        (_download, None),
        (_import, _import_again),
        (_scan, EmailArchive.scan_archive),
        (_rebuild, commands.cmd_rebuild),
    ],
)
def test_ctrl_c_gives_up_the_message_whose_attachment_is_read(archive, monkeypatch, capsys, index, again):
    """It must not count as indexed, and one key press must not wait for the time limit."""
    start, pressed = AttachmentReader._worker, []
    slow_worker = """
import ownmail.attachment_worker as worker
read_text = worker.read_text
def slow(data, *rest):
    while data == b"wombat":
        pass
    read_text(data, *rest)
worker.read_text = slow
main()
"""

    def press():
        pressed.append(time.monotonic())
        os.kill(os.getpid(), signal.SIGINT)

    def interrupted_soon(self):
        process = start(self)
        if self._reads == 2:
            threading.Timer(0.2, press).start()
        return process

    contents = (b"quokka", "a.csv", "text/csv"), (b"wombat", "slow.csv", "text/csv")
    messages = [message(*contents, subject=f"Report {number}") for number in range(2)]
    with monkeypatch.context() as patch:
        patch.setattr(AttachmentReader, "_worker", interrupted_soon)
        patch.setattr(attachment_text, "_START", attachment_text._START.replace("main()\n", slow_worker))
        index(archive, *messages)
    assert time.monotonic() - pressed[0] < attachment_text.MAX_MESSAGE_SECONDS / 2
    assert found(archive, "quokka") == found(archive, "report") == 0
    assert "Stopping after current email" in capsys.readouterr().out

    if again:
        again(archive)
    else:
        _download(archive, *messages)
    assert found(archive, "quokka") == 2


def test_ctrl_c_before_the_worker_starts_is_not_lost():
    with AttachmentReader() as reader:
        reader.interrupt()
        with pytest.raises(KeyboardInterrupt):
            reader.for_message("mail")(TEXT, b"abc", "a.txt")


def test_ctrl_c_during_the_last_reply_is_not_lost(monkeypatch):
    with AttachmentReader() as reader:
        loads = json.loads

        def interrupted(line):
            reply = loads(line)
            if "reason" in reply:
                reader.interrupt()
            return reply

        monkeypatch.setattr(attachment_text.json, "loads", interrupted)
        with pytest.raises(KeyboardInterrupt):
            reader.for_message("mail")(TEXT, b"abc", "a.txt")


# --- Attachments that cannot be read, or only in part -------------------------


def encrypted_zip():
    data = bytearray(docx("<w:p><w:t>quokka</w:t></w:p>"))
    start = 0
    while (start := data.find(b"PK\x01\x02", start)) >= 0:
        data[start + 8] |= 1
        start += 4
    return bytes(data)


BAD = {
    "cut off": (docx("<w:p/>")[:-40], "a.docx", DAMAGED),
    "not an Office file": (b"nothing", "a.xlsx", DAMAGED),
    "zip without a document": (office(), "a.docx", DAMAGED),
    "broken XML": (docx("<w:p>"), "a.docx", DAMAGED),
    "binary text": (b"a\0b", "a.txt", DAMAGED),
    "encrypted Office file": (OLE + "EncryptedPackage".encode("utf-16-le"), "a.docx", ENCRYPTED),
    "encrypted zip": (encrypted_zip(), "a.docx", ENCRYPTED),
    "broken PDF": (b"%PDF-1.4 nothing", "a.pdf", DAMAGED),
    "encrypted PDF": (None, "a.pdf", ENCRYPTED),
}


@pytest.mark.parametrize("case", [pytest.param(case, marks=needs_pypdf if "PDF" in case else ()) for case in BAD])
def test_an_unreadable_attachment_is_reported_and_its_message_is_indexed(archive, add, capsys, case):
    data, name, reason = BAD[case]
    data = data or encrypted_pdf("secret")
    add(message((data, name, BINARY), (b"wombat", "b.csv", "text/csv")))

    assert read(kind_of(data, BINARY, name), data)[1] == reason
    assert found(archive, "subject:report")
    assert found(archive, "wombat")
    out = capsys.readouterr().out
    assert f"Attachments that search covers only in part or not at all: 1 {reason}" in out
    assert f"{name} ({reason})" in out


@needs_pypdf
def test_a_pdf_that_opens_without_a_password_is_read():
    assert read(PDF, encrypted_pdf("")) == ("quokka\n", None)


@needs_pypdf
def test_a_damaged_page_does_not_hide_the_others(monkeypatch):
    from pypdf import PageObject

    extract = PageObject.extract_text

    def fail_on_first(page):
        text = extract(page)
        if "first" in text:
            raise ValueError("bad page")
        return text

    monkeypatch.setattr(PageObject, "extract_text", fail_on_first)
    assert read(PDF, pdf("first", "quokka")) == ("quokka\n", DAMAGED)


@needs_pypdf
def test_pages_after_the_limit_are_left_out(monkeypatch):
    monkeypatch.setattr(attachment_worker, "MAX_PAGES", 1)
    assert read(PDF, pdf("first", "second")) == ("first\n", TOO_LARGE)


@pytest.mark.parametrize("charset", ["utf-16le", "UTF-16BE", "utf_32_le"])
def test_a_declared_wide_charset_needs_no_byte_order_mark(charset):
    with AttachmentReader() as reader:
        assert reader.for_message("mail")(TEXT, "quokka".encode(charset), "a.csv", charset) == "quokka"


@pytest.mark.parametrize("words", ["مرحبا بالعالم", "สวัสดี ชาวโลก", "שלום עולם", "नमस्ते दुनिया"])
@pytest.mark.parametrize("charset", ["utf-16", "utf-16le", "utf-32", "utf-32be"])
@pytest.mark.parametrize("content_type", ["text/plain", "text/csv"])
def test_unicode_text_is_read_in_every_script(charset, words, content_type):
    """The codecs without a byte order in their name write a mark, and need no declaration."""
    declared = f"; charset={charset}" if charset[-2:] in ("le", "be") else ""
    raw = (
        f"Content-Type: multipart/mixed; boundary=b\n\n--b\nContent-Type: {content_type}{declared}\n"
        "Content-Disposition: attachment; filename=a.txt\nContent-Transfer-Encoding: base64\n\n"
        f"{base64.b64encode(words.encode(charset)).decode()}\n--b--\n"
    )
    with AttachmentReader() as reader:
        body = EmailParser.parse_file(content=raw.encode(), read_attachment=reader.for_message("mail"))["body"]
    assert body == words


def test_ascii_text_with_a_wrong_wide_charset_is_not_read_as_that_charset():
    words = "The UTF-16 label IS WRONG. 1"
    raw = f"Content-Type: text/plain; charset=utf-16le\n\n{words}"
    assert EmailParser.parse_file(content=raw.encode())["body"] == words


def test_an_empty_text_with_an_unknown_charset_is_not_an_error():
    assert _decode_body(b"", "bogus") == ""


def test_text_after_the_character_limit_is_left_out():
    assert read(TEXT, b"abcdef", characters=6) == ("abcdef", None)
    assert read(TEXT, b"abcdefg", characters=6) == ("abcdef", TOO_LARGE)
    assert read(OFFICE, docx("<w:p><w:t>abcdefg</w:t></w:p>"), characters=6) == ("\nabcde", TOO_LARGE)


def test_numbers_left_out_do_not_use_up_the_character_limit():
    sheet = f"<row>{'<c><v>7</v></c>' * 1000}<c t='str'><v>quokka</v></c></row>"
    text, reason = read(OFFICE, office(xl__worksheets__sheet1=sheet), characters=10)
    assert (text.split(), reason) == (["quokka"], None)


def test_a_file_that_unpacks_to_too_much_stops_early(monkeypatch):
    monkeypatch.setattr(attachment_worker, "MAX_UNPACKED_BYTES", 100_000)
    bomb = docx("<w:p><w:t>quokka</w:t></w:p>" + " " * 10_000_000)
    assert len(bomb) < 20_000
    text, reason = read(OFFICE, bomb)
    assert (text.split(), reason) == (["quokka"], TOO_LARGE)


def test_a_file_with_too_many_members_is_not_read(monkeypatch):
    monkeypatch.setattr(attachment_worker, "MAX_MEMBERS", 1)
    assert read(OFFICE, SUPPORTED["word"][0]) == ("", TOO_LARGE)


def test_only_the_compression_methods_of_office_files_are_unpacked():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_BZIP2) as archive:
        archive.writestr("word/document.xml", "<t>quokka</t>")
    assert read(OFFICE, stream.getvalue()) == ("", DAMAGED)


def test_entities_are_never_expanded(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("quokka")
    for entity in ('"quokka"', f'SYSTEM "{secret.as_uri()}"'):
        document = f"<!DOCTYPE d [<!ENTITY e {entity}>]><d><t>a &e;</t></d>"
        assert read(OFFICE, office(word__document=document)) == ("", DAMAGED)


def test_time_runs_out_between_blocks_of_xml():
    text, reason = read(OFFICE, SUPPORTED["word"][0], seconds=0)
    assert (text.split(), reason) == (["quokka"], TOO_SLOW)


def test_a_file_that_holds_the_parser_is_stopped_and_the_next_message_is_read(archive, tmp_path, monkeypatch, capsys):
    """The parser does not return in time by itself, so this needs the process to end."""
    monkeypatch.setattr(attachment_text, "MAX_MESSAGE_SECONDS", 0.1)
    monkeypatch.setattr(attachment_text, "EXTRA_SECONDS", 0.1)
    source = tmp_path / "mail"
    source.mkdir()
    slow = (b"<i>x</i>" * 300_000, "slow.html", BINARY)
    (source / "1.eml").write_bytes(message(slow, (b"wombat", "late.csv", "text/csv"), subject="Heavy"))
    (source / "2.eml").write_bytes(message((b"quokka", "b.csv", "text/csv")))
    archive.import_path(source)

    assert found(archive, "subject:heavy") and found(archive, "quokka")
    out = capsys.readouterr().out
    assert "slow.html (too slow)" in out and "late.csv (too slow)" in out


def test_large_attachments_are_not_sent_to_the_worker(archive, add, monkeypatch, capsys):
    monkeypatch.setattr(attachment_text, "MAX_BYTES", 10)
    add(message((b"quokka quokka", "a.csv", "text/csv")))
    assert found(archive, "subject:report") and not found(archive, "quokka")
    assert "a.csv (too large)" in capsys.readouterr().out


def test_attachments_of_one_message_share_a_text_limit(monkeypatch):
    monkeypatch.setattr(attachment_text, "MAX_MESSAGE_CHARACTERS", 8)
    with AttachmentReader() as reader:
        read_attachment = reader.for_message("mail")
        assert [read_attachment(TEXT, b"abcdef", "a.txt") for _ in range(3)] == ["abcdef", "ab", ""]
        assert reader.for_message("other")(TEXT, b"abcdef", "a.txt") == "abcdef"


# --- Text of Office files -------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "words"),
    [
        pytest.param(docx("<w:p><w:t>quo</w:t><w:t>kka</w:t></w:p><w:p><w:t>b</w:t></w:p>"), "quokka b", id="runs"),
        pytest.param(docx("<w:p><w:t>a</w:t><w:tab/><w:t>b</w:t><w:br/><w:t>c</w:t></w:p>"), "a b c", id="breaks"),
        pytest.param(docx("<w:delText>x</w:delText><w:instrText>x</w:instrText><w:t>a</w:t>"), "a", id="not shown"),
        pytest.param(docx("<Choice><w:t>a</w:t></Choice><Fallback><w:t>a</w:t></Fallback>"), "a", id="drawing copies"),
        pytest.param(office(word__header1="<t>a</t>", word__glossary__document="<t>x</t>"), "a", id="word parts"),
        pytest.param(office(ppt__slideLayouts__a="<t>x</t>", ppt__notesSlides__a="<t>a</t>"), "a", id="slide parts"),
        pytest.param(
            office(xl__sharedStrings="<sst><si><t>a</t><rPh><t>x</t></rPh></si><si><t>b</t></si></sst>"),
            "a b",
            id="shared text",
        ),
        pytest.param(
            office(
                xl__worksheets__sheet1='<row><c t="s"><v>7</v></c><c><v>8</v></c>'
                '<c t="str"><f>x</f><v>a</v></c><v>9</v><c t="inlineStr"><is><t>b</t></is></c></row>'
            ),
            "a b",
            id="cells",
        ),
    ],
)
def test_office_text(data, words):
    text, reason = read(OFFICE, data)
    assert (text.split(), reason) == (words.split(), None)


def test_other_packages_are_left_out_without_a_report(archive, add, capsys):
    holds_docx = io.BytesIO()
    with zipfile.ZipFile(holds_docx, "w") as files:
        files.writestr("a.docx", SUPPORTED["word"][0])
    drawing = office(visio__document="<t>x</t>")
    files = [(drawing, "a.vsdx"), (holds_docx.getvalue(), "a.zip"), (drawing[:-40], "b.vsdx")]
    assert all(kind_of(data, BINARY, name) == PACKAGE for data, name in files)
    add(message(*((data, name, BINARY) for data, name in files)))
    assert found(archive, "subject:report")
    assert "Attachments" not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("data", "content_type", "name", "kind"),
    [
        (b"%PDF-1.7", BINARY, "scan", PDF),
        (b"%PDF-1.7", "application/pdf", "a.docx", PDF),
        (b"x", "application/pdf", "", PDF),
        (b"\n%PDF-1.7", BINARY, "scan", PDF),
        (b"see %PDF-1.7", BINARY, "a.log", TEXT),
        (b"see %PDF-1.7", "text/html", "", HTML),
        (b"%PDF-1.7", "text/plain", "a.txt", PDF),
        (b"x", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "", OFFICE),
        (b"PK\x03\x04", BINARY, "photos.zip", None),
        (OLE, BINARY, "old.doc", None),
        (b"x", BINARY, "page.HTM", HTML),
        (b"x", BINARY, "report.hwp", None),
        (b"", BINARY, "a.pdf", None),
    ],
)
def test_kind_of(data, content_type, name, kind):
    assert kind_of(data, content_type, name) == kind


# --- Reports and the worker's life ----------------------------------------------


def test_without_pypdf_everything_else_is_indexed_and_one_hint_is_printed(archive, add, monkeypatch, capsys):
    find_spec = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None if name == "pypdf" else find_spec(name))
    files = [(pdf("quokka"), "a.pdf", "application/pdf")] * 2
    add(message(*files, (b"wombat", "b.csv", "text/csv")))

    assert found(archive, "wombat") and not found(archive, "quokka")
    out = capsys.readouterr().out
    assert "Text of PDF attachments left out of search: 2" in out
    assert out.count("pip install 'ownmail[pdf-search]'") == 1
    assert "a.pdf" not in out


@pytest.mark.parametrize(("list_all", "listed"), [(False, 10), (True, 12)])
def test_the_report_is_short_and_safe_to_print(monkeypatch, capsys, list_all, listed):
    monkeypatch.setattr(attachment_text, "MAX_BYTES", 0)
    with AttachmentReader(list_all) as reader:
        for number in range(12):
            reader.for_message(f"{number}\x1b.eml")(TEXT, b"x", "\x1b[2Ja\n.txt")
    out = capsys.readouterr().out
    assert "\x1b" not in out
    assert out.count("[2Ja .txt (too large)") == listed
    assert ("... and 2 more" in out) == (not list_all)
    assert "12 too large" in out


def test_one_worker_serves_many_attachments_and_ends_with_its_reader(monkeypatch):
    monkeypatch.setattr(attachment_text, "MAX_WORKER_READS", 2)
    workers = []
    with AttachmentReader() as reader:
        for _ in range(3):
            assert reader.for_message("mail")(TEXT, b"abc", "a.txt") == "abc"
            workers.append(reader._process)
        # Ctrl-C reaches every process of the terminal's session, and only the command may act on it
        assert os.getsid(workers[0].pid if workers[0].poll() is None else workers[2].pid) != os.getsid(0)
    assert workers[0] is workers[1] is not workers[2]
    assert all(worker.poll() is not None for worker in workers)


def worker_that(monkeypatch, change):
    """Start workers whose code is changed first. In it, worker is the module and answer its original function."""
    start = attachment_text._START.replace("main()\n", "")
    prepare = "import os, signal, time\nimport ownmail.attachment_worker as worker\nanswer = worker.answer\n"
    monkeypatch.setattr(attachment_text, "_START", f"{start}{prepare}{change}\nmain()\n")


# SIGTERM ends a worker like a crash does. For SIGSEGV, macOS would also show a crash report on every run
CRASHES = """
def crash_on_x(request, data, send):
    if data == b"x":
        send({"text": "found before"})
        os.kill(os.getpid(), signal.SIGTERM)
    answer(request, data, send)
worker.answer = crash_on_x
"""


def test_a_crash_costs_only_the_attachment_that_caused_it(monkeypatch, capsys):
    worker_that(monkeypatch, CRASHES)
    with AttachmentReader() as reader:
        read_attachment = reader.for_message("mail")
        assert [read_attachment(TEXT, data, f"{data}.txt") for data in (b"a", b"x", b"b")] == ["a", "found before", "b"]
    out = capsys.readouterr().out
    assert "not at all: 1 damaged\n" in out and "b'x'.txt (damaged)" in out


def test_a_message_can_end_only_so_many_workers(monkeypatch, capsys):
    monkeypatch.setattr(attachment_text, "MAX_MESSAGE_SECONDS", 1)
    worker_that(monkeypatch, CRASHES)
    with AttachmentReader() as reader:
        read_attachment = reader.for_message("mail")
        for _ in range(9):
            read_attachment(TEXT, b"x", "a.txt")
    counts = capsys.readouterr().out.split("not at all: ")[1].split("\n")[0]
    assert counts in ("7 too slow, 2 damaged", "8 too slow, 1 damaged")


@pytest.mark.parametrize("wait", [True, False], ids=["dead", "dying"])
def test_a_worker_that_dies_after_its_answer_does_not_cost_the_next_attachment(monkeypatch, capsys, wait):
    worker_that(monkeypatch, "worker.answer = lambda *request: (answer(*request), os._exit(3))")
    if not wait:  # The reader then sees it only when it sends the request
        monkeypatch.setattr(subprocess.Popen, "poll", lambda self: None)
    with AttachmentReader() as reader:
        for data in (b"a", b"b"):
            assert reader.for_message("mail")(TEXT, data, "a.txt") == data.decode()
            os.waitid(os.P_PID, reader._process.pid, os.WEXITED | os.WNOWAIT)
    assert capsys.readouterr().out == ""


def test_a_worker_that_does_not_start_is_not_tried_for_the_whole_message(monkeypatch, capsys):
    start = MagicMock(side_effect=OSError("no processes"))
    monkeypatch.setattr(attachment_text.subprocess, "Popen", start)
    with AttachmentReader() as reader:
        for name in ("first", "second"):
            read_attachment = reader.for_message(name)
            assert [read_attachment(TEXT, b"abc", "a.txt") for _ in range(3)] == [""] * 3
    assert start.call_count == 4
    assert f"not at all: 6 {NOT_READ}\n" in capsys.readouterr().out


def test_the_worker_ends_when_the_command_is_killed():
    """The command cannot stop it then, and a slow attachment would keep it for up to a minute."""
    command = """
import time
from ownmail import attachment_text
busy = "import _watch as watch; import time; watch(); print('ready', flush=True); time.sleep(60)"
attachment_text._START = attachment_text._START.replace("import main\\nmain()", busy)
worker = attachment_text.AttachmentReader()._worker()
worker.stdout.readline()
print(worker.pid, flush=True)
time.sleep(60)
"""
    with subprocess.Popen([sys.executable, "-c", command], stdout=subprocess.PIPE) as process:
        worker = int(process.stdout.readline())
        os.kill(worker, 0)
        process.kill()
    deadline = time.monotonic() + 10
    with pytest.raises(ProcessLookupError):
        while time.monotonic() < deadline:
            os.kill(worker, 0)
            time.sleep(0.02)


@pytest.mark.parametrize(
    ("start", "reason"),
    [
        ("raise SystemExit(1)", NOT_READ),
        (STARTED + "os.kill(os.getpid(), signal.SIGTERM)", DAMAGED),
        (STARTED + "os.close(1); time.sleep(60)", TOO_LARGE),
    ],
    ids=["import error", "crash", "killed"],
)
def test_a_worker_that_dies_is_reported(archive, add, monkeypatch, capsys, start, reason):
    monkeypatch.setattr(attachment_text, "_START", start)
    add(message((b"quokka", "a.csv", "text/csv")))
    assert found(archive, "subject:report")
    assert f"a.csv ({reason})" in capsys.readouterr().out


def test_a_worker_that_takes_too_much_memory_is_stopped(monkeypatch, capsys):
    limit = "import ownmail.attachment_worker as worker\nworker.MAX_MEMORY = 300 * 1024 * 1024\nmain()"
    monkeypatch.setattr(attachment_text, "_START", attachment_text._START.replace("main()", limit))
    with AttachmentReader() as reader:
        reader.for_message("mail")(HTML, b"<br>" * 4_000_000, "a.html")
    assert "a.html (too large)" in capsys.readouterr().out


def test_long_text_arrives_whole():
    words = " ".join(map(str, range(50_000)))
    data = docx(f"<w:p><w:t>{words}</w:t></w:p>")
    text, reason = read(OFFICE, data, characters=len(words) + 100)
    assert (text.strip(), reason) == (words, None)
