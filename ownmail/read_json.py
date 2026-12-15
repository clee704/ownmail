"""Decode selected local messages using the existing read-only archive view."""

import json
from pathlib import Path

from ownmail.parser import EmailParser
from ownmail.search_json import message_status, pagination, validate_search_pagination
from ownmail.search_readonly import SearchUnavailable

DEFAULT_BODY_LIMIT = 20000
MAX_BODY_LIMIT = 100000


class MessageParseError(Exception):
    """The local message could not be parsed for reading."""


def validate_body_limit(limit: int) -> None:
    """Bound returned text in Unicode characters before opening local data."""
    if type(limit) is not int or not 1 <= limit <= MAX_BODY_LIMIT:
        raise ValueError(f"body limit must be an integer from 1 to {MAX_BODY_LIMIT}")


def _message_fields(archive, message_id: str, row: tuple, body_limit: int, info: dict | None) -> dict:
    """Decode one readable message; row comes from get_readable_email and info from active_infos."""
    if message_id.startswith("active-"):
        path = Path(row[1])
        raw = archive.active_cache().read(message_id)
    else:
        root = archive.archive_dir.resolve()
        try:
            path = (root / row[1]).resolve(strict=True)
            if not path.is_relative_to(root) or not path.is_file():
                raise SearchUnavailable("Message file is outside the archive or is not a regular file")
            raw = path.read_bytes()
        except RuntimeError as error:
            raise SearchUnavailable("Message file is unavailable") from error
    try:
        parsed = EmailParser.parse_file(content=raw, for_reading=True)
    except Exception as error:
        raise MessageParseError("Message content could not be parsed") from error
    body = parsed["body"]
    return {
        "id": message_id,
        "sender": parsed["sender"],
        "subject": parsed["subject"],
        "recipients": parsed["recipients"],
        "date": parsed["date_str"],
        "body": body[:body_limit],
        "body_limit": body_limit,
        "truncated": len(body) > body_limit,
        "attachment_names": parsed["attachment_names"],
        **message_status(message_id, info),
        "original": {"uri": path.resolve().as_uri(), "media_type": "message/rfc822"},
    }


def _readable_row(archive, message_id: str) -> tuple:
    row = archive.get_readable_email(message_id)
    if row is None:
        raise LookupError("Message ID was not found in the local archive or Active cache")
    return row


def read_message_json(archive, message_id: str, *, body_limit: int = DEFAULT_BODY_LIMIT) -> str:
    """Return decoded content, exact filename boundaries and an original file URI.

    The caller owns the TASK111 acquisition context and its final consistency
    check; emit this result only after that context has closed successfully.
    """
    validate_body_limit(body_limit)
    row = _readable_row(archive, message_id)
    fields = _message_fields(archive, message_id, row, body_limit, archive.active_info(message_id))
    return json.dumps(fields, ensure_ascii=False)


def _thread_members(archive, message_id: str, infos: dict) -> list[tuple[str, tuple]]:
    """Return readable (ID, row) pairs in a message's stored thread, oldest first.

    A cached copy of an archived message reads as the archived copy, as in
    search. Members in ownmail's Trash are left out unless selected. Undated
    messages follow dated ones.
    """
    members = {}
    for member in archive.db.get_thread_member_ids(message_id):
        info = infos.get(member) if member.startswith("active-") else None
        member = (info and info["archive_id"]) or member
        row = archive.get_readable_email(member)
        if row is not None and (member == message_id or not row[5]):
            members[member] = row

    def order(member):
        db = archive.active_cache().db if member.startswith("active-") else archive.db
        with db._connect() as conn:
            found = conn.execute("SELECT email_date FROM emails WHERE email_id = ?", (member,)).fetchone()
        date = found[0] if found else None
        return date is None, date or "", member

    return [(member, members[member]) for member in sorted(members, key=order)]


def read_thread_json(archive, message_id: str, *, limit: int, offset: int, body_limit: int) -> str:
    """Return one page of a message's thread, each entry shaped like read_message_json.

    An entry whose file cannot be read or parsed carries an error instead, so
    one bad message does not hide the rest. The caller owns the acquisition
    context, as for read_message_json.
    """
    validate_search_pagination(limit, offset)
    validate_body_limit(body_limit)
    _readable_row(archive, message_id)
    infos = archive.active_infos()
    members = _thread_members(archive, message_id, infos)
    messages = []
    for member, row in members[offset : offset + limit]:
        try:
            messages.append(_message_fields(archive, member, row, body_limit, infos.get(member)))
        except MessageParseError as error:
            messages.append({"id": member, "error": {"code": "parse_failed", "message": str(error)}})
        except (SearchUnavailable, OSError, ValueError) as error:
            messages.append({"id": member, "error": {"code": "unavailable", "message": str(error)}})
    return json.dumps(
        {
            "id": message_id,
            "messages": messages,
            "pagination": pagination(limit, offset, len(members) > offset + limit),
        },
        ensure_ascii=False,
    )
