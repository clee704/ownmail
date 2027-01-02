"""Consolidate disposable live copies with independently owned messages."""

import hashlib
import json
from contextlib import closing
from functools import partial

from ownmail import sidecar
from ownmail.config import active_entry_status, active_scope_signature, get_source_by_name
from ownmail.index_connection import connect_index
from ownmail.query import parse_query
from ownmail.search_limit import search_time_limit

_OWNED_COLUMNS = "email_id, filename, downloaded_at, content_hash, account, trashed_at, original_filename, provider_id"


class OwnedLookup:
    """Index one account's owned candidates, for a live sync or for the given cache entries."""

    def __init__(self, archive, account: str, entries: list[dict] | None = None):
        self._archive = archive
        self._account = account
        self._by_hash = {}
        self._by_provider_id = {}
        query, values = f"SELECT {_OWNED_COLUMNS} FROM emails WHERE account = ?", [account]
        if entries is not None:
            # No index covers content_hash, so one query per entry would scan the account each time.
            hashes = [entry["content_hash"] for entry in entries]
            provider_ids = [provider_id for entry in entries for provider_id in _provider_ids(entry)]
            query += " AND (content_hash IN (SELECT value FROM json_each(?))"
            query += " OR provider_id IN (SELECT value FROM json_each(?)))"
            values += [json.dumps(hashes), json.dumps(provider_ids)]
        with archive.db._connect() as conn:
            for row in conn.execute(query, values):
                self._remember(row)

    def _remember(self, row: tuple) -> None:
        self._by_hash.setdefault(row[3], {})[row[0]] = row
        self._by_provider_id.setdefault(row[7], {})[row[0]] = row

    def add(self, email_id: str) -> None:
        """Add a newly captured message from its account-scoped index row."""
        with closing(connect_index(self._archive.db.db_path)) as conn, conn:
            row = conn.execute(
                f"SELECT {_OWNED_COLUMNS} FROM emails WHERE email_id = ? AND account = ?",
                (email_id, self._account),
            ).fetchone()
        if row:
            self._remember(row)

    def candidates(self, entry: dict) -> list[tuple]:
        """Select candidates without replacing the caller's file verification."""
        if entry["account"] != self._account:
            return []
        rows = dict(self._by_hash.get(entry["content_hash"], {}))
        for provider_id in _provider_ids(entry):
            rows.update(self._by_provider_id.get(provider_id, {}))
        return list(rows.values())


def capture_id(source_name: str, account: str, identity: str) -> str:
    """Namespace new captures without changing the existing archive schema."""
    return "live:" + hashlib.sha256(json.dumps([source_name, account, identity]).encode()).hexdigest()


def _provider_ids(entry: dict) -> tuple[str, str]:
    """IDs under which the archive can hold this entry's message."""
    return capture_id(entry["source_name"], entry["account"], entry["identity"]), entry["provider_id"]


def owned_match(archive, entry: dict, *, include_trash: bool = True, lookup: OwnedLookup | None = None) -> tuple | None:
    """Match verified owned files by identity or bytes; a null hash requires identity."""
    source_root = archive.get_emails_dir(entry["source_name"]).resolve()
    archive_root = archive.archive_dir.resolve()
    if not source_root.is_relative_to(archive_root):
        return None
    if lookup is not None:
        candidates = lookup.candidates(entry)
    else:
        with archive.db._connect() as conn:
            candidates = conn.execute(
                f"SELECT {_OWNED_COLUMNS} "
                "FROM emails WHERE account = ? AND (content_hash = ? OR provider_id IN (?, ?))",
                (entry["account"], entry["content_hash"], *_provider_ids(entry)),
            ).fetchall()
    matches = []
    identity_matches = []
    for candidate in candidates:
        if candidate[5] and not include_trash:
            continue
        path = archive.archive_dir / candidate[1]
        try:
            resolved = path.resolve(strict=True)
            metadata = sidecar.read_metadata(path)
            provenance = metadata.get("capture", {}) if metadata else {}
            if not isinstance(provenance, dict):
                provenance = {}
            original_source = (archive.archive_dir / candidate[6]).resolve() if candidate[6] else None
            same_source = resolved.is_relative_to(source_root) or (
                candidate[5]
                and (
                    (original_source is not None and original_source.is_relative_to(source_root))
                    or (
                        provenance.get("source_name") == entry["source_name"]
                        and provenance.get("account") == entry["account"]
                    )
                )
            )
            if (
                not resolved.is_relative_to(archive_root)
                or not same_source
                or not resolved.is_file()
                or hashlib.sha256(resolved.read_bytes()).hexdigest() != candidate[3]
            ):
                continue
        except (OSError, RuntimeError):
            continue
        same_identity = (
            provenance.get("source_name") == entry["source_name"]
            and provenance.get("account") == entry["account"]
            and provenance.get("identity") == entry["identity"]
            and provenance.get("content_hash") == candidate[3]
        ) or (entry["identity"] == "gmail:" + entry["provider_id"] and candidate[7] == entry["provider_id"])
        if same_identity:
            identity_matches.append(candidate[:6])
        elif candidate[3] == entry["content_hash"]:
            matches.append(candidate[:6])
    preferred = identity_matches or matches
    return preferred[0] if len(preferred) == 1 else None


def archive_links(archive, index_memo=None) -> dict[str, str]:
    """Map cached IDs to verified owned copies visible in ordinary results.

    With an index_memo, unchanged index rows are not read again. The files of
    the owned copies always are.
    """
    cache = archive.active_cache()
    if cache is None:
        return {}
    by_account = {}
    for entry in cache.list_entries():
        by_account.setdefault(entry["account"], []).append(entry)
    links = {}
    for account, entries in by_account.items():
        load = partial(OwnedLookup, archive, account, entries)
        fields = ("source_name", "identity", "provider_id", "content_hash")
        key = (account, *(tuple(entry[field] for field in fields) for entry in entries))
        lookup = index_memo.get(key, load) if index_memo else load()
        for entry in entries:
            owned = owned_match(archive, entry, include_trash=False, lookup=lookup)
            if owned:
                links[entry["id"]] = owned[0]
    return links


def active_info(archive, email_id: str) -> dict | None:
    """Read freshness from the cache independently of the archive's labels."""
    return active_infos(archive).get(email_id)


def active_infos(archive, index_memo=None) -> dict[str, dict]:
    """Build reading metadata once for a page of results; see archive_links for index_memo."""
    cache = archive.active_cache()
    if cache is None:
        return {}
    links = archive_links(archive, index_memo)
    result = {}
    for entry in cache.list_entries():
        try:
            status = cache.source_status(entry["source_name"], entry["account"]) or {}
        except (OSError, ValueError):
            status = {}
        reason = active_entry_status(archive.config, entry)
        if reason is None and not status:
            reason = "Refresh metadata is unavailable"
        if reason is None:
            source = get_source_by_name(archive.config, entry["source_name"])
            key = "active_exclude_labels" if source["type"] == "gmail_api" else "active_exclude_folders"
            if status.get("active_scope_signature") != active_scope_signature(source["type"], source.get(key)):
                reason = "Active mail has not been refreshed for the current scope"
            elif entry["checked_at"] != status.get("checked_at"):
                reason = "This message was not checked in the latest Active refresh"
            elif entry["state"] == "unknown":
                reason = "Message state is unrecognized"
        info = {
            "active": True,
            "cache_id": entry["id"],
            "archive_id": links.get(entry["id"]),
            "archived": entry["id"] in links,
            "source_name": entry["source_name"],
            "roles": entry["roles"],
            "checked_at": entry["checked_at"],
            "content_at": entry["content_at"],
            "complete": reason is None,
            "reason": reason,
            "refresh_error": status.get("error"),
        }
        result[entry["id"]] = info
        if info["archive_id"]:
            result[info["archive_id"]] = info
    return result


def search(archive, query: str, *, account=None, limit=50, offset=0, sort="relevance", tz=None):
    """Search both indexes, merge matches, and paginate with Active mail first.

    Raises:
        SearchStopped: The search took too long
    """
    parsed = parse_query(query, tz=tz)
    if parsed.has_error():
        return []
    # Opening the cache can index its mail again, and the links read whole files. Neither
    # depends on the query, so they come before the time limit starts.
    cache = archive.active_cache()
    links = archive_links(archive)
    options = {"account": account, "limit": limit, "offset": offset, "sort": sort, "tz": tz}
    with search_time_limit():
        if cache is None:
            return archive.db.search(query, **options)
        return _search_both(archive, cache, query, parsed, links, **options)


def _search_both(archive, cache, query: str, parsed, links: dict[str, str], *, limit, offset, sort, **options):
    """Search the archive and the Active cache for one page of rows."""
    options.update(
        limit=-1 if limit < 0 else max(0, offset) + limit + len(links), offset=0, sort=sort, _with_order=True
    )
    linked_ids = set(links.values())
    linked = archive.db.search(query, _active_ids=linked_ids, _active=True, **options) if links else []
    live = cache.db.search(query, _active_ids=None, _archived_ids=set(links), **options)
    rows = {row[0]: row for row in linked}
    with archive.db._connect() as conn:
        for row in live:
            archive_id = links.get(row[0])
            if archive_id:
                if archive_id in rows:
                    continue
                owned = conn.execute(
                    "SELECT email_id, filename, subject, sender, date_str, snippet, has_attachments "
                    "FROM emails WHERE email_id = ? AND trashed_at IS NULL",
                    (archive_id,),
                ).fetchone()
                if owned:
                    rows[archive_id] = (*owned, row[-1])
                    continue
            try:
                path = cache.path(row[0])
            except (OSError, ValueError):
                continue
            rows[row[0]] = (row[0], str(path), *row[2:])
    relevance = sort == "relevance" and parsed.has_fts()
    undated = "~" if sort == "date_asc" else ""  # Sorts after every date in either direction
    ordered = sorted(
        rows.values(),
        key=lambda row: (row[-1] or (0 if relevance else undated), row[0]),
        reverse=not relevance and sort != "date_asc",
    )
    start = max(0, offset)
    page = ordered[start:] if limit < 0 else ordered[start : start + limit]
    if limit < 0 or len(page) < limit:
        # Every Active match precedes the rest of the archive, so SQL can skip to this page.
        options.update(limit=-1 if limit < 0 else limit - len(page), offset=max(0, start - len(ordered)))
        page += archive.db.search(query, _active_ids=linked_ids, _active=False, **options)
    return [row[:-1] for row in page]


def search_matches(
    archive, query: str, links: dict[str, str], *, sort: str, tz=None, only_ids=None, limit=-1, exact_quotes=True
) -> list[tuple]:
    """Return every match of a query in both indexes, merged as search merges them, unordered.

    Each match is (email_id, email_date, rank, active). A cached copy of an
    archived message counts as the archived one. links comes from archive_links,
    and only_ids limits the search to those messages. limit stops each index
    after that many matches, whichever come first. Without exact_quotes, quoted
    words also match their other forms.
    """
    options = {
        "sort": sort,
        "tz": tz,
        "limit": limit,
        "_matches_only": True,
        "_only_ids": only_ids,
        "_exact_quotes": exact_quotes,
    }
    linked_ids = set(links.values())
    rows = archive.db.search(query, _active_ids=linked_ids, **options)
    matches = {row[0]: (*row, row[0] in linked_ids) for row in rows}
    cache = archive.active_cache()
    if cache is None:
        return list(matches.values())
    for cached_id, email_date, rank in cache.db.search(query, _active_ids=None, _archived_ids=set(links), **options):
        email_id = links.get(cached_id, cached_id)
        if email_id == cached_id:
            try:
                cache.path(cached_id)
            except (OSError, ValueError):
                continue
        matches.setdefault(email_id, (email_id, email_date, rank, True))
    return list(matches.values())
