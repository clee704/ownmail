"""YAML utilities using ruamel.yaml for comment-preserving round-trip editing."""

import os
import tempfile
from contextlib import suppress
from io import StringIO
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

from ownmail.durable import flush_file, flush_path
from ownmail.file_access import UnsafeConfigError, access_problem

_MAX_LINKS = 10  # Between the given path and the configuration file


def _make_yaml() -> YAML:
    """Create a configured YAML instance for round-trip operations."""
    yml = YAML()
    yml.preserve_quotes = True
    return yml


def load_yaml(source: str | Path | StringIO) -> dict[str, Any]:
    """Load YAML from a file path or string content.

    Args:
        source: File path (str or Path) or StringIO with YAML content

    Returns:
        Parsed dictionary (empty dict if content is empty/None)

    Raises:
        UnsafeConfigError: Another user than root owns the file or can change it
    """
    yml = _make_yaml()
    if isinstance(source, StringIO):
        return yml.load(source) or {}
    path = Path(source)
    with open(path) as f:
        opened = [(path.resolve(), os.fstat(f.fileno()))]
        # Someone who can change only a folder can still put a link there, to a file of this user
        link = path
        while link.is_symlink():
            if len(opened) > _MAX_LINKS:
                raise UnsafeConfigError(f"{path} leads through more than {_MAX_LINKS} symbolic links")
            opened.append((link, link.lstat()))
            link = link.parent / link.readlink()
        for checked, status in opened:
            problem = access_problem(checked, status, private=False)
            if problem:
                raise UnsafeConfigError(problem)
        return yml.load(f) or {}


def save_yaml(data: dict[str, Any], dest: str | Path) -> None:
    """Replace a YAML file in one step, preserving comments and formatting.

    An interrupted write leaves the old file whole. The new file keeps its mode and,
    if this user may set them, its owner and group. A symbolic link stays a link.

    Args:
        data: Dictionary to write (may be a ruamel CommentedMap for round-trip)
        dest: File path to write to
    """
    yml = _make_yaml()
    path = Path(dest).resolve()
    old = path.stat() if path.exists() else None
    descriptor, temporary = tempfile.mkstemp(prefix=".ownmail-config-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as f:
            yml.dump(data, f)
            flush_file(f)
        if old and os.name != "nt":  # It has no such owners, and could not rename a read-only file
            for owner in (-1, old.st_uid):  # Setting the group is often possible when setting the owner is not
                with suppress(OSError):
                    os.chown(temporary, owner, old.st_gid)
            mode = old.st_mode & 0o777
            if os.stat(temporary).st_gid != old.st_gid:
                mode &= 0o707 | (mode & 0o007) << 3  # The new group gets no more than all users have
            os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    with suppress(OSError):  # The new file is in place, so the save did not fail
        flush_path(path.parent)
