"""Flush files and folders to disk, so that a power loss does not undo a completed save."""

import errno
import os
import sys
from pathlib import Path
from typing import IO

# The answers of a file system that cannot flush. Mail is still saved there.
_REFUSED = (errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS, errno.ENOTTY)
# Some give these answers for a folder, or for a file that is open only for reading
_REFUSED_READ_ONLY = (*_REFUSED, errno.EBADF, errno.EROFS)


def _flush(descriptor: int, refused: tuple[int, ...] = _REFUSED) -> None:
    try:
        os.fsync(descriptor)
    except OSError as error:
        if error.errno not in refused:
            raise


def flush_file(stream: IO) -> None:
    """Flush a file that is open for writing. Do this before the file gets its final name."""
    stream.flush()
    _flush(stream.fileno())


def flush_path(path: Path) -> None:
    """Flush a file that is in place, or the names in a folder after its new files were flushed and renamed.

    On macOS, fsync leaves data in the cache of the drive. This call empties that
    cache, which also completes the earlier flush of each file.
    """
    if os.name == "nt":  # It can flush only a file that is open for writing
        return
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except PermissionError:  # A folder can take new files although this user cannot read it
        return
    try:
        if sys.platform == "darwin":
            import fcntl

            try:
                fcntl.fcntl(descriptor, fcntl.F_FULLFSYNC)
                return
            except OSError as error:
                if error.errno not in _REFUSED_READ_ONLY:
                    raise
        _flush(descriptor, _REFUSED_READ_ONLY)
    finally:
        os.close(descriptor)
