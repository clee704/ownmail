"""Flush files and folders to disk, so that a power loss does not undo a completed save."""

import errno
import os
import sys
from pathlib import Path
from typing import IO

# The answers of a file system that cannot flush. Mail is still saved there.
_REFUSED = (errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS)


def _flush(descriptor: int) -> None:
    try:
        os.fsync(descriptor)
    except OSError as error:
        if error.errno not in _REFUSED:
            raise


def flush_file(stream: IO) -> None:
    """Flush a file that is open for writing. Do this before the file gets its final name."""
    stream.flush()
    _flush(stream.fileno())


def flush_folder(path: Path) -> None:
    """Flush the names in a folder, after its new files were flushed and renamed.

    On macOS, fsync leaves data in the cache of the drive. This call empties that
    cache, which also completes the earlier flush of each file.
    """
    if os.name == "nt":  # It cannot flush a folder
        return
    descriptor = os.open(path, os.O_RDONLY)
    try:
        if sys.platform == "darwin":
            import fcntl

            try:
                fcntl.fcntl(descriptor, fcntl.F_FULLFSYNC)
                return
            except OSError:
                pass  # Some file systems support only fsync
        _flush(descriptor)
    finally:
        os.close(descriptor)
