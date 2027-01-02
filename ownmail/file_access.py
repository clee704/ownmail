"""Checks that other users of the computer cannot control a file that ownmail trusts."""

import os
import shlex
import stat
from pathlib import Path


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
    if status.st_uid not in ((os.getuid(),) if private else (os.getuid(), 0)):
        return f"{path} belongs to another user. If you trust what it contains, run: sudo chown -h {os.getuid()} {name}"
    # The mode of a symbolic link has no effect
    if not stat.S_ISLNK(status.st_mode) and status.st_mode & (0o077 if private else 0o022):
        if private:
            return f"Other users can access {path}. Run: chmod 600 {name}"
        return f"Other users can change {path}. Check what it contains, then run: chmod go-w {name}"
    return None
