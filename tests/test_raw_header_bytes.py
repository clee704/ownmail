"""Messages whose Message-ID, Date or From holds raw 8-bit bytes, which RFC 5322 forbids."""

import base64
import email.utils
import hashlib
import re
import sqlite3
from functools import partial
from unittest.mock import MagicMock

import pytest

from ownmail import archive as archive_module
from ownmail import live_sync
from ownmail.archive import EmailArchive
from ownmail.commands import cmd_rebuild
from ownmail.providers.gmail import GmailProvider
from ownmail.providers.imap import ImapProvider
from tests.test_live_sync import MailServer, message, sync

RAW = "From: alice@example.com\nSubject: synthetic{0}\nMessage-ID: <{0}@example.com>\nDate: {1}\n\nreadable body {0}\n"
DATE = "Mon, 1 Jan 2024 10:00:00 +0900"
STORED_DATE = "2024-01-01T01:00:00+00:00"


def raw_message(message_id="plain", date=DATE):
    return RAW.format(message_id, date).encode("cp949")


# Two IDs that differ only in their raw bytes, and a date with a raw time zone name.
MESSAGES = [raw_message("가"), raw_message("나"), raw_message(date=f"{DATE} (대한민국 표준시)")]


def rows(archive):
    with sqlite3.connect(archive.db.db_path) as conn:
        return conn.execute("SELECT provider_id, filename, email_date FROM emails ORDER BY provider_id").fetchall()


def assert_stored_and_searchable(archive, messages=MESSAGES):
    stored = rows(archive)
    assert {(archive.archive_dir / filename).read_bytes() for _, filename, _ in stored} == set(messages)
    assert [date for *_, date in stored] == [STORED_DATE] * len(messages)
    assert len(archive.search("readable")) == len(messages)


@pytest.fixture
def archive(tmp_path):
    return EmailArchive(tmp_path / "archive")


@pytest.fixture
def source(tmp_path):
    folder = tmp_path / "source"
    folder.mkdir()
    for number, raw in enumerate(MESSAGES):
        (folder / f"{number}.eml").write_bytes(raw)
    return folder


def test_import_keeps_every_message_and_recognizes_a_second_import(archive, source):
    assert archive.import_path(source)["imported_count"] == 3
    assert_stored_and_searchable(archive)
    assert {provider_id for provider_id, *_ in rows(archive)} == {
        *(f"local:sha256:{hashlib.sha256(raw).hexdigest()}" for raw in MESSAGES[:2]),
        "local:<plain@example.com>",
    }
    assert archive.import_path(source)["duplicate_count"] == 3


def test_scan_restores_the_same_records(archive, source):
    archive.import_path(source)
    before = rows(archive)
    with sqlite3.connect(archive.db.db_path) as conn:
        conn.execute("DELETE FROM emails")

    assert archive.scan_archive()["imported_count"] == 3
    assert rows(archive) == before


def test_rebuild_keeps_records_and_dates(archive, source):
    archive.import_path(source)
    before = rows(archive)
    with sqlite3.connect(archive.db.db_path) as conn:
        conn.execute("UPDATE emails SET email_date = NULL")

    cmd_rebuild(archive, force=True)

    assert rows(archive) == before
    assert_stored_and_searchable(archive)


@pytest.mark.parametrize(
    ("date", "expected"),
    [
        ("월, 1 Jan 2024 10:00:00 +0900", STORED_DATE),
        ("월, 1 1 2024 10:00:00 +9", STORED_DATE),
        ("날짜 없음", None),
    ],
)
def test_raw_date_text_is_parsed_or_left_unknown(archive, tmp_path, date, expected):
    source = tmp_path / "source.eml"
    source.write_bytes(raw_message(date=date))

    assert archive.import_email(source) == "imported"
    ((_, filename, stored),) = rows(archive)
    assert stored == expected
    assert filename.startswith("sources/local/2024/01/20240101_010000_" if expected else "sources/local/unknown/")


def test_raw_sender_name_does_not_stop_an_import(archive, tmp_path, monkeypatch):
    # Python versions without strict address parsing raise for a header with raw bytes.
    monkeypatch.setattr(archive_module, "parseaddr", partial(email.utils.parseaddr, strict=False))
    source = tmp_path / "source.eml"
    source.write_bytes(raw_message().replace(b"alice@", "앨리스 <alice@".encode("cp949"), 1))

    assert archive.import_path(source)["imported_count"] == 1
    assert archive.db.get_email_by_id(archive.db.make_email_id("unknown", "local:<plain@example.com>"))


def test_gmail_download_stores_and_indexes(archive, monkeypatch):
    provider = GmailProvider(account="alice@example.com", keychain=MagicMock())
    provider._service = service = MagicMock()
    payloads = {str(n): {"id": str(n), "raw": base64.urlsafe_b64encode(raw).decode()} for n, raw in enumerate(MESSAGES)}

    def new_batch(callback):
        requests = []
        batch = MagicMock()
        batch.add.side_effect = lambda request, request_id: requests.append(request_id)
        batch.execute.side_effect = lambda: [callback(key, payloads[key], None) for key in requests]
        return batch

    service.new_batch_http_request.side_effect = new_batch
    monkeypatch.setattr(provider, "get_new_message_ids", lambda *args, **kwargs: (list(payloads), None))
    monkeypatch.setattr(provider, "get_current_sync_state", lambda: "1")

    assert archive.backup(provider)["success_count"] == 3
    assert_stored_and_searchable(archive)
    assert [provider_id for provider_id, *_ in rows(archive)] == ["0", "1", "2"]


def test_imap_download_stores_and_indexes_without_merging(archive, monkeypatch):
    monkeypatch.setattr("ownmail.providers.imap.FOLDER_BATCH_DELAY", 0)
    provider = ImapProvider(account="alice@example.com", keychain=MagicMock())
    provider._conn = conn = MagicMock()
    conn.list.return_value = ("OK", [b'(\\HasNoChildren) "/" "Work"'])
    conn.select.return_value = ("OK", [b"3"])
    conn.response.return_value = ("OK", [b"1"])

    def uid(command, *args):
        if command.lower() == "search":
            return "OK", [b"1 2 3"]
        data = []
        for number in map(int, args[0].split(",")):
            raw = MESSAGES[number - 1]
            if "MESSAGE-ID" in args[1]:
                raw = re.search(rb"Message-ID:.*\n", raw).group()
            data += [(b"%d (UID %d BODY[] {%d}" % (number, number, len(raw)), raw), b")"]
        return "OK", data

    conn.uid.side_effect = uid

    assert archive.backup(provider)["success_count"] == 3
    assert_stored_and_searchable(archive)
    assert [provider_id for provider_id, *_ in rows(archive)] == ["Work:1", "Work:2", "Work:3"]


@pytest.mark.parametrize("filters", [{}, {"since": "2024-01-01", "until": "2024-01-02"}])
def test_active_mail_capture_stores_and_indexes(archive, filters):
    server = MailServer(message(str(n), state="eligible", raw=raw) for n, raw in enumerate(MESSAGES))

    result = sync(archive, server, **filters)

    assert (result["success_count"], result["error_count"]) == (3, 0)
    assert_stored_and_searchable(archive)
    assert {provider_id for provider_id, *_ in rows(archive)} == {
        live_sync.capture_id(server.source_name, server.account, f"epoch:10:{n}") for n in range(3)
    }
