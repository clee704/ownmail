"""YAML utilities using ruamel.yaml for comment-preserving round-trip editing."""

import os
from io import StringIO
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

from ownmail.file_access import UnsafeConfigError, access_problem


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
        # Someone who can change only the folder can still put a link there, to a file of this user
        for checked, status in ((path.resolve(), os.fstat(f.fileno())), (path, path.lstat())):
            problem = access_problem(checked, status, private=False)
            if problem:
                raise UnsafeConfigError(problem)
        return yml.load(f) or {}


def save_yaml(data: dict[str, Any], dest: str | Path) -> None:
    """Save data to a YAML file, preserving comments and formatting.

    Args:
        data: Dictionary to write (may be a ruamel CommentedMap for round-trip)
        dest: File path to write to
    """
    yml = _make_yaml()
    path = Path(dest)
    with open(path, "w") as f:
        yml.dump(data, f)
