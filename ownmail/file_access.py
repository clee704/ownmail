"""Keep other users of the computer away from the files that ownmail trusts and creates."""

import os
import shlex
import stat
from contextlib import suppress
from pathlib import Path

from ownmail.durable import flush_path


class UnsafeConfigError(Exception):
    """Another user can change the configuration file, which decides where passwords go."""


def access_problem(path: Path, status: os.stat_result, *, private: bool) -> str | None:
    """Say why another user controls a file and how to repair that, or return None.

    A private file belongs to this user, and only this user can open it. Any other
    file can also belong to root, and other users can read it but not change it.
    """
    if os.name == "nt":  # It has no such owners and modes
        return None
    name = shlex.quote(str(path))
    # The mode of a symbolic link has no effect
    exposed = not stat.S_ISLNK(status.st_mode) and status.st_mode & (0o077 if private else 0o022)
    repair = f"chmod {'600' if private else 'go-w'} {name}"
    if status.st_uid not in ((os.getuid(),) if private else (os.getuid(), 0)):
        command = f"sudo chown -h {os.getuid()} {name}" + (f" && {repair}" if exposed else "")
        return f"{path} belongs to another user. If you trust what it contains, run: {command}"
    if exposed:
        if private:
            return f"Other users can access {path}. Run: {repair}"
        return f"Other users can change {path}. Check what it contains, then run: {repair}"
    return None


def private_opener(path: str, flags: int) -> int:
    """Open a file for open(), which then creates it for this user only."""
    return os.open(path, flags, 0o600)


def make_private_folder(path: Path) -> None:
    """Create a folder and the missing ones above it for this user only.

    An existing folder keeps its mode, because its owner can share it on purpose.
    """
    if path == path.parent or path.is_dir():
        return
    make_private_folder(path.parent)
    path.mkdir(mode=0o700, exist_ok=True)  # With parents=True, the folders above would get the default mode
    try:
        flush_path(path.parent)
    except BaseException:
        with suppress(OSError):
            path.rmdir()  # The next call must create and flush it again
        raise
