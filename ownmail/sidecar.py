"""Per-email sidecar metadata files for labels/tags.

Each .eml file gets a JSON sidecar with the same basename (.json instead
of .eml), holding its labels/tags. The sidecar is the source of truth -
the database's email_labels table (and any future notmuch tag index) is
a derived, rebuildable cache. If the database is lost, labels can be
recovered by re-reading the sidecars; if a sidecar and the database
disagree, the sidecar wins.

Writes are atomic (flushed temp file in the same directory + os.rename) so
a crash or power loss never leaves a partially-written sidecar.
"""

from __future__ import annotations

import errno
import json
import os
import tempfile
from collections.abc import Callable
from pathlib import Path

from ownmail.download_lock import SidecarLock
from ownmail.durable import flush_file
from ownmail.file_access import make_private_folder

SIDECAR_VERSION = 1


class UnreadableSidecar(Exception):
    """A sidecar exists but cannot be read or parsed, so nothing may replace it."""


def sidecar_path(eml_path: Path) -> Path:
    """Return the sidecar path for a given .eml file (same basename, .json)."""
    return eml_path.with_suffix(".json")


def load_labels(eml_path: Path) -> list[str] | None:
    """Read labels from an email's sidecar file, for a caller that can write them back.

    Returns:
        List of labels (may be empty) if a sidecar exists, or None if
        there is no sidecar for this email yet.

    Raises:
        UnreadableSidecar: The sidecar exists but cannot be read or parsed
    """
    data = load_metadata(eml_path)
    if data is None:
        return None
    return [str(label) for label in data.get("labels", [])]


def load_metadata(eml_path: Path) -> dict | None:
    """Read a complete sidecar, or return None if it is missing.

    Raises:
        UnreadableSidecar: The sidecar exists but cannot be read or parsed
    """
    path = sidecar_path(eml_path)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError as error:
        if path.is_symlink():
            raise UnreadableSidecar("The label sidecar is a broken link") from error
        return None
    except OSError as error:
        raise UnreadableSidecar(f"The label sidecar cannot be read: {error.strerror}") from error
    except (ValueError, RecursionError) as error:
        raise UnreadableSidecar("The label sidecar is not valid JSON") from error
    if not isinstance(data, dict) or not isinstance(data.get("labels", []), list):
        raise UnreadableSidecar("The label sidecar is malformed")
    return data


def read_labels(eml_path: Path) -> list[str] | None:
    """Read labels from an email's sidecar, or return None if it is missing or unreadable."""
    try:
        return load_labels(eml_path)
    except UnreadableSidecar:
        return None


def read_metadata(eml_path: Path) -> dict | None:
    """Read a complete sidecar, or return None if it is missing or unreadable."""
    try:
        return load_metadata(eml_path)
    except UnreadableSidecar:
        return None


def write_labels(eml_path: Path, labels: list[str]) -> None:
    """Atomically write labels to an email's sidecar file.

    Args:
        eml_path: Path to the .eml file (sidecar is derived from this)
        labels: Labels/tags to store (order preserved, duplicates removed)
    """
    # Dedup while preserving order
    seen = set()
    deduped = []
    for label in labels:
        if label not in seen:
            seen.add(label)
            deduped.append(label)

    write_metadata(eml_path, {"version": SIDECAR_VERSION, "labels": deduped})


def update_labels(
    archive_root: Path, eml_path: Path, change: Callable[[list[str] | None], list[str]]
) -> tuple[list[str] | None, list[str]]:
    """Change the labels of a saved email without losing what others write to its sidecar.

    Args:
        archive_root: Archive that the email belongs to
        eml_path: Path to the .eml file
        change: Returns the new labels for the saved ones, or for None if there is no sidecar yet

    Returns:
        The labels before and after

    Raises:
        UnreadableSidecar: The sidecar exists but cannot be read or parsed
        FileNotFoundError: The email is no longer at this path, for example because it moved to Trash
    """
    with SidecarLock(archive_root):
        if not eml_path.exists():
            raise FileNotFoundError(errno.ENOENT, "The message file is missing or was moved")
        before = load_labels(eml_path)
        after = list(dict.fromkeys(change(before)))
        if after != before:
            write_metadata(eml_path, {**(load_metadata(eml_path) or {}), "version": SIDECAR_VERSION, "labels": after})
    return before, after


def write_metadata(eml_path: Path, data: dict) -> None:
    """Atomically write a complete sidecar, retaining caller-supplied metadata."""
    path = sidecar_path(eml_path)
    make_private_folder(path.parent)

    fd, temp_path = tempfile.mkstemp(dir=path.parent, suffix=".json.tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
            flush_file(f)
        os.rename(temp_path, path)
    except BaseException:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
        raise
