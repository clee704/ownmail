"""The encoding audit script reads archives in the current schema."""

import sys

import pytest

from ownmail.archive import EmailArchive
from scripts import audit_encoding

CLEAN = b"From: sender@example.test\r\nSubject: Synthetic\r\n\r\nBody\r\n"
DAMAGED_ATTACHMENT = (
    b"From: sender@example.test\r\nSubject: Synthetic\r\nMIME-Version: 1.0\r\n"
    b'Content-Type: multipart/mixed; boundary="part"\r\n\r\n'
    b"--part\r\nContent-Type: text/plain\r\n\r\nBody\r\n"
    b"--part\r\nContent-Type: application/octet-stream\r\n"
    b"Content-Disposition: attachment; filename*=utf-8''damaged%EF%BF%BD.bin\r\n\r\ndata\r\n"
    b"--part--\r\n"
)


@pytest.mark.parametrize(
    "raw, status, expected",
    [
        (CLEAN, 0, "No encoding issues found"),
        (DAMAGED_ATTACHMENT, 1, "Email ID: synthetic-id\nFile: message.eml\n  [attachment] replacement_char"),
    ],
    ids=["clean", "damaged"],
)
def test_audit_scans_current_schema(tmp_path, monkeypatch, capsys, raw, status, expected):
    archive = EmailArchive(tmp_path / "archive")
    (archive.archive_dir / "message.eml").write_bytes(raw)
    archive.db.mark_downloaded("synthetic-id", "synthetic", "message.eml")
    config = tmp_path / "config.yaml"
    config.write_text(f"archive_root: {archive.archive_dir}\n")
    monkeypatch.setattr(sys, "argv", ["audit_encoding.py", "--config", str(config)])

    with pytest.raises(SystemExit) as stopped:
        audit_encoding.main()

    output = capsys.readouterr().out
    assert stopped.value.code == status
    assert "Emails checked: 1\n" in output
    assert expected in output


def test_audit_reads_the_configured_database(tmp_path, monkeypatch, capsys):
    db_dir = tmp_path / "database"
    archive = EmailArchive(tmp_path / "archive", {"db_dir": str(db_dir)})
    (archive.archive_dir / "message.eml").write_bytes(CLEAN)
    archive.db.mark_downloaded("synthetic-id", "synthetic", "message.eml")
    config = tmp_path / "config.yaml"
    config.write_text(f"archive_root: {archive.archive_dir}\ndb_dir: {db_dir}\n")
    monkeypatch.setattr(sys, "argv", ["audit_encoding.py", "--config", str(config)])

    with pytest.raises(SystemExit):
        audit_encoding.main()

    assert "Emails checked: 1\n" in capsys.readouterr().out
    assert not (archive.archive_dir / "ownmail.db").exists()
