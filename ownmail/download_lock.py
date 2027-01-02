"""Process locks: one download, `scan` or `verify --fix` per archive, one sidecar change or sanitizer install."""

import errno
import os
import stat
import sys
from contextlib import suppress
from pathlib import Path

from ownmail.file_access import private_opener


class LockHeld(Exception):
    """Another process holds the lock."""


class DownloadInProgress(LockHeld):
    """Another process is downloading into this archive, scanning it or repairing it."""


class ProcessLock:
    """Hold a process lock on a file until the context exits. If it is held, fail, or wait if `wait` is set."""

    held_error = LockHeld
    held_message = "Another process holds this lock."
    wait = False

    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._file = open(self.path, "a+b", opener=private_opener)
        try:
            self._make_private()
            if sys.platform == "win32":
                import msvcrt

                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_LOCK if self.wait else msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file.fileno(), fcntl.LOCK_EX if self.wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException as exc:
            self._file.close()
            if isinstance(exc, OSError) and exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise self.held_error(self.held_message) from exc
            raise
        return self

    def _make_private(self) -> None:
        """Keep other users from opening the lock file of an earlier version, because they could hold the lock."""
        if os.name == "nt":  # It has no such modes
            return
        status = os.fstat(self._file.fileno())
        mode = stat.S_IMODE(status.st_mode)
        if mode & 0o077 and stat.S_ISREG(status.st_mode) and status.st_nlink == 1:
            with suppress(OSError):  # Another user owns it, or the file system has no modes
                if os.path.samestat(self.path.lstat(), status):  # A link can lead to a file with another purpose
                    os.fchmod(self._file.fileno(), mode & 0o700)

    def __exit__(self, exc_type, exc_value, traceback):
        # Closing releases the OS lock; retaining the inode avoids races with waiters.
        self._file.close()


class DownloadLock(ProcessLock):
    """Hold a nonblocking lock on an archive's downloads until the context exits."""

    held_error = DownloadInProgress
    held_message = "A download, 'scan' or 'verify --fix' is already running for this archive."

    def __init__(self, archive_root: Path):
        self.archive_root = archive_root.resolve()
        super().__init__(self.archive_root / ".download.lock")


class SidecarLock(ProcessLock):
    """Wait for, then hold, the lock on changes to an archive's label sidecars.

    Hold it only while one message's sidecar is read and replaced, or moves with its message.
    Never wait for the database's write lock meanwhile: others take this lock while they hold that one.
    """

    wait = True

    def __init__(self, archive_root: Path):
        super().__init__(archive_root.resolve() / ".sidecar.lock")
