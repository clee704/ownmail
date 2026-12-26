"""Words inside attachments are searchable, and a bad attachment costs only its own text."""

import importlib.util
import io
import os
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

from ownmail import attachment_text, attachment_worker, commands
from ownmail.archive import EmailArchive
from ownmail.attachment_text import (
    DAMAGED,
    ENCRYPTED,
    HTML,
    NOT_READ,
    OFFICE,
    PDF,
    TEXT,
    TOO_LARGE,
    TOO_SLOW,
    AttachmentReader,
    kind_of,
)
from ownmail.parser import EmailParser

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


def test_a_file_declared_as_text_is_indexed_by_its_contents(archive, add):
    data = docx("<w:p><w:t>quokka</w:t></w:p>")
    add(message((data, "a.docx", "text/plain")))
    assert found(archive, "quokka")
    assert not found(archive, "document.xml")


def test_an_attached_text_file_is_read_once_as_message_text():
    """It was indexed in full before attachments were read, so no limit applies to it."""
    read_attachment = MagicMock(return_value="quokka")
    raw = message((b"quokka", "a.txt", "text/plain"))
    assert EmailParser.parse_file(content=raw, read_attachment=read_attachment)["body"].count("quokka") == 1
    read_attachment.assert_not_called()


def test_reading_a_message_leaves_attachment_contents_out():
    raw = message((b"name\nquokka\n", "a.csv", "text/csv"))
    assert "quokka" not in EmailParser.parse_file(content=raw, for_reading=True)["body"]


def _download(archive, *messages):
    provider = MagicMock(account="reader@example.test", source_name="synthetic")
    provider.name = "imap"
    results = {str(number): (raw, [], None) for number, raw in enumerate(messages)}
    provider.get_new_message_ids.return_value = (list(results), None)
    provider.download_message.side_effect = lambda message_id: results[message_id][:2]
    provider.download_messages_batch.return_value = results
    provider.get_current_sync_state.return_value = None
    archive.backup(provider)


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


def _rebuild_file(archive, *messages):
    _not_indexed(archive, messages)
    commands.cmd_rebuild(archive, file_path=archive.archive_dir / "0.eml")


@pytest.mark.parametrize("index", [_download, _import, _scan, _rebuild, _rebuild_file])
def test_every_way_of_indexing_reads_attachments_and_reports_a_bad_one(archive, capsys, index):
    index(archive, message((b"quokka", "a.csv", "text/csv"), (b"PK\x03\x04", "bad.docx", BINARY)))
    assert found(archive, "quokka")
    assert "bad.docx (damaged)" in capsys.readouterr().out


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
    start = AttachmentReader._worker

    def interrupted_soon(self):
        process = start(self)
        if self._reads == 2:
            threading.Timer(0.2, os.kill, (os.getpid(), signal.SIGINT)).start()
        return process

    monkeypatch.setattr(AttachmentReader, "_worker", interrupted_soon)
    slow = (b"wombat " + b"<i>x</i>" * 300_000, "slow.html", BINARY)
    messages = [message((b"quokka", "a.csv", "text/csv"), slow, subject=f"Report {number}") for number in range(2)]
    index(archive, *messages)
    assert found(archive, "quokka") == found(archive, "report") == 0
    assert "Stopping after current email" in capsys.readouterr().out

    monkeypatch.setattr(AttachmentReader, "_worker", start)
    monkeypatch.setattr(attachment_text, "MAX_BYTES", 1000)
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


def test_text_after_the_character_limit_is_left_out():
    assert read(TEXT, b"abcdef", characters=6) == ("abcdef", None)
    assert read(TEXT, b"abcdefg", characters=6) == ("abcdef", TOO_LARGE)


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
                '<c t="str"><f>x</f><v>a</v></c><c t="inlineStr"><is><t>b</t></is></c></row>'
            ),
            "a b",
            id="cells",
        ),
    ],
)
def test_office_text(data, words):
    text, reason = read(OFFICE, data)
    assert (text.split(), reason) == (words.split(), None)


@pytest.mark.parametrize(
    ("data", "content_type", "name", "kind"),
    [
        (b"%PDF-1.7", BINARY, "scan", PDF),
        (b"%PDF-1.7", "application/pdf", "a.docx", PDF),
        (b"x", "application/pdf", "", PDF),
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
        # Ctrl-C reaches every process of the terminal's session, and the current message must finish
        assert os.getsid(workers[0].pid if workers[0].poll() is None else workers[2].pid) != os.getsid(0)
    assert workers[0] is workers[1] is not workers[2]
    assert all(worker.poll() is not None for worker in workers)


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
        ("import os, signal; os.kill(os.getpid(), signal.SIGSEGV)", DAMAGED),
        ("import os, time; os.close(1); time.sleep(60)", TOO_LARGE),
    ],
    ids=["import error", "crash", "killed"],
)
def test_a_worker_that_dies_is_reported(archive, add, monkeypatch, capsys, start, reason):
    monkeypatch.setattr(attachment_text, "_START", start)
    add(message((b"quokka", "a.csv", "text/csv")))
    assert found(archive, "subject:report")
    assert f"a.csv ({reason})" in capsys.readouterr().out


def test_a_worker_that_the_system_refuses_is_reported(monkeypatch, capsys):
    monkeypatch.setattr(attachment_text.subprocess, "Popen", MagicMock(side_effect=OSError("no processes")))
    with AttachmentReader() as reader:
        assert reader.for_message("mail")(TEXT, b"abc", "a.txt") == ""
    assert NOT_READ in capsys.readouterr().out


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
