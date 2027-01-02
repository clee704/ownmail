"""Group search matches into conversations for the web lists.

A conversation is the stored thread membership of doc-11 as the reader sees it:
messages in ownmail's Trash are left out, and a cached copy of an archived
message counts as the archived one. It is listed when any of its messages
matches the search.
"""

import json
from dataclasses import dataclass

from ownmail.active_search import search_matches
from ownmail.search_limit import search_time_limit
from ownmail.threads import thread_ids

_MESSAGE_COLUMNS = "email_id, subject, sender, date_str, snippet, has_attachments, account, email_date"


@dataclass(frozen=True)
class ConversationMessage:
    """The indexed fields one list row shows."""

    email_id: str
    subject: str | None
    sender: str | None
    date_str: str | None
    snippet: str | None
    has_attachments: int
    account: str | None
    email_date: str | None


@dataclass(frozen=True)
class Conversation:
    """Visible messages, oldest first, and the IDs of those that match the search."""

    messages: list[ConversationMessage]
    matching_ids: frozenset[str]

    @property
    def matching(self) -> list[ConversationMessage]:
        return [message for message in self.messages if message.email_id in self.matching_ids]

    @property
    def newest_match(self) -> ConversationMessage:
        """The matching message with the latest date, or an undated one if none has a date."""
        return next((message for message in reversed(self.matching) if message.email_date), self.matching[-1])


def _links(infos: dict[str, dict]) -> dict[str, str]:
    """Map cached IDs to the archived copies that stand for them."""
    return {info["cache_id"]: info["archive_id"] for info in infos.values() if info["archive_id"]}


def _load_messages(archive, thread_of: dict[str, str], infos: dict) -> dict[str, list[ConversationMessage]]:
    """Load the visible messages of each thread, oldest first with undated ones last."""
    owned = {email_id for email_id in thread_of if not email_id.startswith("active-")}
    cached = {email_id for email_id in thread_of.keys() - owned if email_id in infos}

    def read(db, ids, where=""):
        with db._connect() as conn:
            return conn.execute(
                f"SELECT {_MESSAGE_COLUMNS} FROM emails WHERE email_id IN (SELECT value FROM json_each(?)){where}",
                (json.dumps(list(ids)),),
            ).fetchall()

    rows = read(archive.db, owned, " AND trashed_at IS NULL")
    if cached:
        rows += [row for row in read(archive.active_cache().db, cached) if archive.get_readable_email(row[0])]
    threads: dict[str, list[ConversationMessage]] = {}
    for row in rows:
        threads.setdefault(thread_of[row[0]], []).append(ConversationMessage(*row))
    for messages in threads.values():
        messages.sort(key=lambda m: (m.email_date is None, m.email_date or "", m.email_id))
    return threads


@search_time_limit()
def search_conversations(
    archive, query: str, infos: dict[str, dict], *, limit: int, offset: int, sort: str, tz=None
) -> tuple[list[Conversation], int]:
    """Return one page of matching conversations and how many match in total.

    Conversations with a matching Active message come first, as Active messages
    do in the message list. Within each part, date orders use the newest
    matching message, with undated conversations last, and relevance uses the
    best match. infos comes from archive.active_infos.

    Raises:
        SearchStopped: The search took too long
    """
    links = _links(infos)
    matches = search_matches(archive, query, links, sort=sort, tz=tz)
    if matches and matches[0][2] is not None:
        matches.sort(key=lambda match: (match[2], match[0]))
    else:
        matches.sort(key=lambda match: (match[1] or "", match[0]), reverse=True)
    with archive.db._connect() as conn:
        members = thread_ids(conn)
    # A conversation takes the place of its first match in this order.
    groups: dict[str, list[str]] = {}
    active_threads = set()
    dated_threads = set()
    for email_id, email_date, _, active in matches:
        thread_id = members.get(email_id, email_id)
        groups.setdefault(thread_id, []).append(email_id)
        if active:
            active_threads.add(thread_id)
        if email_date:
            dated_threads.add(thread_id)
    ordered = list(groups)
    if sort == "date_asc":
        ordered.reverse()
        ordered.sort(key=lambda thread_id: thread_id not in dated_threads)
    ordered.sort(key=lambda thread_id: thread_id not in active_threads)

    page = ordered[max(0, offset) : max(0, offset) + limit]
    shown = set(page)
    thread_of = {email_id: thread_id for thread_id in page for email_id in groups[thread_id]}
    for email_id, thread_id in members.items():
        if thread_id in shown:
            thread_of.setdefault(links.get(email_id, email_id), thread_id)
    threads = _load_messages(archive, thread_of, infos)
    # A message trashed or pruned since the search leaves its conversation.
    conversations = [Conversation(threads.get(thread_id, []), frozenset(groups[thread_id])) for thread_id in page]
    return [conversation for conversation in conversations if conversation.matching], len(ordered)


@search_time_limit()
def read_conversation(archive, email_id: str, query: str, infos: dict[str, dict], *, tz=None) -> Conversation:
    """Return the whole conversation of one message, marking the messages that match a search.

    Raises:
        SearchStopped: The search took too long
    """
    links = _links(infos)
    members = archive.db.get_thread_member_ids(email_id)
    matches = search_matches(archive, query, links, sort="date_desc", tz=tz, only_ids=members)
    thread_of = {links.get(member, member): email_id for member in members}
    messages = _load_messages(archive, thread_of, infos).get(email_id, [])
    return Conversation(messages, frozenset(match[0] for match in matches))
