"""Thread grouping from message headers.

Each indexed message stores the header inputs that grouping needs; components
are computed from those inputs alone. The rules are specified in
backlog/docs/doc-11.
"""

import json
import re
import sqlite3
from contextlib import closing
from email.message import Message
from email.parser import BytesHeaderParser
from pathlib import Path

# RFC 5322 msg-id is id-left "@" id-right in printable ASCII. Requiring text on
# both sides keeps a placeholder such as <unknown>, which unrelated mail shares,
# from joining conversations. Raw 8-bit header bytes arrive as surrogates, which
# SQLite cannot store, so such tokens count as malformed.
IDENTIFIER_RE = re.compile(r"<[\x21-\x3b\x3d\x3f\x41-\x7e]+@[\x21-\x3b\x3d\x3f-\x7e]+>")


def _without_comments(value: str) -> str:
    """Drop RFC 5322 comments and quoted strings from a header value.

    Comments nest, and both escape characters with a backslash. A <...> token
    is kept verbatim up to ">" or whitespace, which a valid identifier never
    holds, so its own characters never open a comment or a quoted string.
    """
    kept = []
    depth = 0
    quoted = token = escaped = False
    for char in value:
        if escaped:
            escaped = False
        elif token:
            kept.append(char)
            token = char != ">" and not char.isspace()
        elif char == "\\" and (depth or quoted):
            escaped = True
        elif quoted:
            quoted = char != '"'
        elif char == "(":
            depth += 1
        elif char == ")" and depth:
            depth -= 1
        elif depth:
            continue
        elif char == '"':
            quoted = True
        else:
            kept.append(char)
            token = char == "<"
    return "".join(kept)


def _identifiers(msg: Message, name: str) -> list[str]:
    """Return valid <...> identifiers from every raw `name` header, in order."""
    found = []
    for key, value in msg.raw_items():
        if key.lower() == name.lower():
            found.extend(IDENTIFIER_RE.findall(_without_comments(str(value))))
    return found


def derive_thread_inputs(msg: Message) -> dict:
    """Derive a message's grouping inputs from its identifier headers."""
    message_ids = _identifiers(msg, "Message-ID")
    return {
        "message_id": message_ids[0] if message_ids else None,
        "references": _identifiers(msg, "References"),
        "in_reply_to": _identifiers(msg, "In-Reply-To"),
    }


def message_identifiers(raw: bytes) -> frozenset[str]:
    """Return every <...> token that can link a message, or its header alone, to another.

    Server cleanup holds linked mail, so malformed identifiers, which grouping
    ignores, count here.
    """
    found: set[str] = set()
    for key, value in BytesHeaderParser().parsebytes(raw).raw_items():
        if key.lower() in {"message-id", "references", "in-reply-to"}:
            found.update(re.findall(r"<[^<>\s]+>", str(value)))
    return frozenset(found)


def set_thread_inputs(conn: sqlite3.Connection, email_id: str, inputs: dict) -> None:
    """Replace an indexed message's grouping inputs, keyed to its emails row."""
    conn.execute(
        """
        INSERT OR REPLACE INTO thread_inputs (email_id, message_id, references_json, in_reply_to_json)
        SELECT email_id, ?, ?, ? FROM emails WHERE email_id = ?
        """,
        (
            inputs["message_id"],
            json.dumps(inputs["references"]),
            json.dumps(inputs["in_reply_to"]),
            email_id,
        ),
    )


def group_threads(records) -> dict[str, str]:
    """Map each message in a multi-message thread to its thread ID.

    Messages sharing any identifier, as their own Message-ID or as a referenced
    one, form a component, whether or not an indexed message carries it.

    Args:
        records: Iterable of (email_id, message_id, references, in_reply_to) tuples

    Returns:
        {email_id: thread_id} for components of two or more messages, where
        thread_id is the component's smallest email_id.
    """
    parent: dict = {}

    def find(node):
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(a, b):
        parent[find(a)] = find(b)

    records = list(records)
    for email_id, message_id, references, in_reply_to in records:
        node = ("email", email_id)
        find(node)
        for identifier in ([message_id] if message_id else []) + list(references) + list(in_reply_to):
            union(node, ("id", identifier))

    members: dict = {}
    for email_id, *_ in records:
        members.setdefault(find(("email", email_id)), []).append(email_id)
    thread_ids = {}
    for group in members.values():
        if len(group) >= 2:
            thread_ids.update(dict.fromkeys(group, min(group)))
    return thread_ids


def _read_inputs(conn: sqlite3.Connection) -> list[tuple]:
    rows = conn.execute("SELECT email_id, message_id, references_json, in_reply_to_json FROM thread_inputs").fetchall()
    return [(email_id, message_id, json.loads(refs), json.loads(irt)) for email_id, message_id, refs, irt in rows]


def inputs_version(db_path) -> tuple:
    """A value that changes when messages or their inputs are added to the index."""
    with closing(sqlite3.connect(Path(db_path).as_uri() + "?mode=ro", uri=True)) as conn:
        return conn.execute("SELECT (SELECT COUNT(*) FROM emails), COUNT(*), MAX(rowid) FROM thread_inputs").fetchone()


def linked_identifiers(db_path, identifiers) -> frozenset[str]:
    """Add every identifier that indexed messages connect to the given ones.

    Raises:
        LookupError: Some messages have no inputs, so a connection can be missing
    """
    by_identifier: dict[str, list[frozenset[str]]] = {}
    with closing(sqlite3.connect(Path(db_path).as_uri() + "?mode=ro", uri=True)) as conn:
        if conn.execute("SELECT 1 FROM emails WHERE email_id NOT IN (SELECT email_id FROM thread_inputs)").fetchone():
            raise LookupError("Messages without thread inputs")
        for _, message_id, references, in_reply_to in _read_inputs(conn):
            connected = frozenset([*([message_id] if message_id else []), *references, *in_reply_to])
            for identifier in connected:
                by_identifier.setdefault(identifier, []).append(connected)
    linked, queue = set(identifiers), list(identifiers)
    while queue:
        for connected in by_identifier.pop(queue.pop(), ()):
            queue += connected - linked
            linked |= connected
    return frozenset(linked)


def refresh_threads(db_path, active_db_path=None) -> None:
    """Recompute thread membership from every stored input.

    Reads inputs from the archive database and, when given and readable, the
    Active cache database, then replaces the archive's membership. One
    transaction holds the archive's write lock from the read to the
    replacement: overlapping refreshes publish in the order they read, and an
    interrupted refresh keeps the previous membership.
    """
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        records = _read_inputs(conn)
        if active_db_path is not None:
            try:
                active_uri = Path(active_db_path).resolve().as_uri() + "?mode=ro"
                with closing(sqlite3.connect(active_uri, uri=True)) as active:
                    records += _read_inputs(active)
            except (sqlite3.Error, ValueError):
                pass  # No usable Active index: absent, older than thread inputs, or damaged
        members = group_threads(records)
        conn.execute("DELETE FROM thread_members")
        conn.executemany("INSERT INTO thread_members (email_id, thread_id) VALUES (?, ?)", members.items())


def thread_member_ids(conn: sqlite3.Connection, email_id: str) -> list[str]:
    """Return the sorted IDs in a message's thread, read from stored membership only.

    A message without a membership row, or a database that predates
    thread_members, yields the message alone.
    """
    try:
        rows = conn.execute(
            """SELECT email_id FROM thread_members
               WHERE thread_id = (SELECT thread_id FROM thread_members WHERE email_id = ?)""",
            (email_id,),
        ).fetchall()
    except sqlite3.OperationalError as e:
        if "no such table" not in str(e):
            raise
        return [email_id]
    return sorted({email_id, *(row[0] for row in rows)})


def thread_ids(conn: sqlite3.Connection) -> dict[str, str]:
    """Map every message in a multi-message thread to its thread ID."""
    return dict(conn.execute("SELECT email_id, thread_id FROM thread_members"))
