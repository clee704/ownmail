"""A time limit for the index reads of one search.

One search runs many statements on several connections: results, counts, threads
and the Active index. They share one deadline. Commands that maintain the index
never enter search_time_limit, so nothing stops them.
"""

import sqlite3
import time
from contextlib import contextmanager, suppress
from contextvars import ContextVar

# An ordinary search takes well under a second, or a few seconds from a slow disk.
SEARCH_SECONDS = 15

# SQLite looks at the clock after this many instructions. A full-text instruction can
# take a tenth of a millisecond, so a search ends within about 0.1 s of its deadline.
_CHECK_INTERVAL = 1000


class SearchStopped(Exception):
    """A search ran longer than its time limit."""

    def __init__(self):
        super().__init__(
            f"The search was stopped because it took longer than {SEARCH_SECONDS} seconds. "
            "Use fewer terms, or put more letters before each *."
        )


class _TimeLimit:
    def __init__(self, seconds: float):
        self._deadline = time.monotonic() + seconds
        self._connections = set()
        self.stopped = False

    def _check(self) -> bool:
        self.stopped = time.monotonic() > self._deadline
        return self.stopped

    def watch(self, conn: sqlite3.Connection) -> None:
        if self._check():  # Statements too short for a check could otherwise go on
            raise SearchStopped
        conn.set_progress_handler(self._check, _CHECK_INTERVAL)
        self._connections.add(conn)

    def release(self) -> None:
        for conn in self._connections:
            with suppress(sqlite3.ProgrammingError):  # Most are closed by now
                conn.set_progress_handler(None, 0)


_current: ContextVar[_TimeLimit | None] = ContextVar("search_time_limit", default=None)


@contextmanager
def search_time_limit(seconds: float = SEARCH_SECONDS):
    """Raise SearchStopped if the index reads in this block go on for longer than this."""
    limit = _TimeLimit(seconds)
    token = _current.set(limit)
    try:
        yield
    except sqlite3.OperationalError as e:
        if limit.stopped:
            raise SearchStopped from e
        raise
    finally:
        _current.reset(token)
        limit.release()


def watch_connection(conn: sqlite3.Connection) -> None:
    """Apply the time limit of the running search, if there is one, to a connection."""
    if limit := _current.get():
        limit.watch(conn)
