"""The one way to open the search index."""

import sqlite3


def connect_index(database, **options) -> sqlite3.Connection:
    """Open an index without trusting the triggers and views stored in it.

    They can come from a planted file, and SQLite would otherwise let them call
    any function or virtual table. The setting lasts as long as the connection.
    """
    conn = sqlite3.connect(database, **options)
    conn.execute("PRAGMA trusted_schema = OFF")
    return conn
