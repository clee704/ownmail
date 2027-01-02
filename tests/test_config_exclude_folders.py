"""exclude_folders entries as YAML reads them: what is taken as a folder name and what is refused."""

import pytest

from ownmail.config import load_config, validate_config


def errors(tmp_path, value):
    path = tmp_path / "config.yaml"
    path.write_text(
        f"archive_root: {tmp_path}\nsources:\n  - name: mail\n    type: imap\n    host: imap.example.com\n"
        "    account: reader@example.com\n    auth:\n      secret_ref: keychain:mail\n"
        f"    exclude_folders: {value}\n"
    )
    return validate_config(load_config(path))


@pytest.mark.parametrize(
    "value", ["", "[]", "[R&D]", "['R&-D']", "[2024]", "[yes]", "['2024-01-01']", "['0123']", '["true"]']
)
def test_names_are_accepted(tmp_path, value):
    assert errors(tmp_path, value) == []


@pytest.mark.parametrize(
    "entry,read",
    [
        ("2024-01-01", "2024-01-01"),
        ("true", "True"),
        ("0123", "123"),
        ("1_000", "1000"),
        ("0x1F", "31"),
        ("2024.10", "2024.1"),
        ("null", "None"),
        ("{2024-01-01: x}", "2024"),
    ],
)
def test_entry_that_yaml_changed_is_refused(tmp_path, entry, read):
    (error,) = errors(tmp_path, f"[Work, {entry}]")
    assert "exclude_folders entry 2 is not text" in error and read in error and "in quotes" in error


def test_single_name_is_not_a_list(tmp_path):
    assert errors(tmp_path, "Newsletters") == ["Source 'mail': exclude_folders must be a list of folder names"]
