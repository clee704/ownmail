"""Values read from the archive index, kept until the index changes."""

import os
import sqlite3
import threading
from pathlib import Path

from ownmail.index_connection import connect_index


class IndexMemo:
    """Reuse what a page reads from the index until something writes to it."""

    def __init__(self, db_path):
        self._db_path = db_path
        self._lock = threading.Lock()
        self._conn = None  # Stays open to see changes: data_version means something only on one connection
        self._file = None
        self._version = None
        self._values = {}

    def get(self, key, read):
        """Return what read() gave for this key since the last change to the index, or call it."""
        # Held while reading, so that pages opened together read once.
        with self._lock:
            version = self._current_version()
            if version is None:
                return read()
            if version != self._version:
                self._version, self._values = version, {}
            if key not in self._values:
                self._values[key] = read()
            return self._values[key]

    def _current_version(self):
        """Return a value that each write changes, or None when the index cannot be watched."""
        try:
            info = os.stat(self._db_path)
            file = (info.st_dev, info.st_ino)
            if file != self._file:  # A new index can take the place of a deleted one
                if self._conn is not None:
                    self._conn.close()
                uri = Path(self._db_path).resolve().as_uri() + "?mode=rw"
                self._conn = connect_index(uri, uri=True, check_same_thread=False)
                self._file = file
            return file, self._conn.execute("PRAGMA data_version").fetchone()[0]
        except (OSError, sqlite3.Error):
            return None
