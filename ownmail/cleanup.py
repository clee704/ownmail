"""Preview or trash verified server copies without changing the owned archive."""

import hashlib
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from ownmail import roles
from ownmail.cleanup_verify import CleanupHold, index_path, iter_candidate_ids, verify_local
from ownmail.durable import flush_path
from ownmail.index_connection import connect_index
from ownmail.live import IdentityLost, LiveLookupError
from ownmail.providers.base import ConnectionLost
from ownmail.sidecar import sidecar_path
from ownmail.threads import linked_identifiers, message_identifiers


def match_remote(owned, current):
    """Hold unless a fresh server read is the same finished message as the owned copy."""
    if current is None:
        raise CleanupHold("Server copy is absent")
    if current.message_id != owned.provider_id or current.identity_token != owned.identity:
        raise CleanupHold("Server message identity does not match the owned copy")
    if current.state != "eligible" or current.roles.intersection({roles.INBOX, roles.DRAFTS, roles.TRASH, roles.SPAM}):
        raise CleanupHold("Server message is Active, discarded, or unconfirmed")
    if owned.moved and not current.download_allowed:
        raise CleanupHold("Moved to a folder that the source excludes: " + ", ".join(current.labels))
    if not isinstance(current.raw, bytes) or hashlib.sha256(current.raw).hexdigest() != owned.content_hash:
        raise CleanupHold("Server contents do not match the owned copy")
    if current.raw_doubt:
        raise CleanupHold(current.raw_doubt)


class _ActiveLinks:
    """Conversations that Active mail belongs to, by the headers that group threads.

    The archive supplies filed messages in between: a reply can name only the
    one before it. They can add a hold and never clear one.
    """

    def __init__(self, archive_root, db_path):
        self._archive_root = archive_root
        self._db_path = db_path
        self._conn = None  # Stays open to see changes: data_version means something only on one connection
        self._read = None  # What the links were computed from
        self._linked = frozenset()

    def close(self):
        if self._conn is not None:
            self._conn.close()

    def require_none(self, active, raw):
        try:
            if self._conn is None:
                index = index_path(Path(self._archive_root).resolve(strict=True), self._db_path)
                self._conn = connect_index(index.as_uri() + "?mode=ro", uri=True)
            # A download can add messages during the run
            current = (active, self._conn.execute("PRAGMA data_version").fetchone()[0])
            if current != self._read:
                self._linked = linked_identifiers(self._conn, active)
                self._read = current
        except LookupError as error:
            raise CleanupHold("Conversation links are incomplete; run ownmail rebuild --threads-only") from error
        except (OSError, sqlite3.Error, ValueError, TypeError) as error:
            raise CleanupHold("Conversation links could not be read from the archive index") from error
        if not self._linked.isdisjoint(message_identifiers(raw)):
            raise CleanupHold("Linked to a message in Inbox or Drafts")


def _remote_copy(provider, owned, links):
    """Require fresh message and thread observations in the verified account."""
    current = None if provider.is_absent(owned.provider_id) else provider.read_live_message(owned.provider_id)
    match_remote(owned, current)

    started = datetime.now(timezone.utc)
    protection = provider.check_thread_protection(owned.provider_id)
    if (
        protection.source_name != owned.source_name
        or protection.account != owned.account
        or protection.message_id != owned.provider_id
    ):
        raise CleanupHold("Thread observation does not match this source, account, and message")
    if not protection.allows_cleanup:
        raise CleanupHold(protection.reason or "Thread activity is present or unconfirmed")
    if protection.thread_id != current.thread_id:
        raise CleanupHold("Thread observation is of another conversation")
    if (
        not isinstance(protection.checked_at, datetime)
        or protection.checked_at.tzinfo is None
        or protection.checked_at < started
        or protection.checked_at > datetime.now(timezone.utc)
    ):
        raise CleanupHold("Thread observation is stale or invalid")
    if not isinstance(current.thread_id, str) or not current.thread_id:
        if protection.active_identifiers is None:
            raise CleanupHold("Server thread identity is unavailable")
        links.require_none(protection.active_identifiers, current.raw)
    return current


def _same_owned_copy(first, current):
    # Local label edits remain authoritative and do not change message identity.
    return all(
        getattr(first, field) == getattr(current, field)
        for field in ("email_id", "filename", "source_name", "account", "provider_id", "identity", "content_hash")
    )


def _flush_owned_copy(archive_root, owned):
    """Flush the copy that stays, because scan also indexes files whose first flush failed or never happened."""
    try:
        path = Path(archive_root).resolve(strict=True) / owned.filename
        for item in (path, sidecar_path(path), path.parent):
            flush_path(item)
    except OSError as error:
        raise CleanupHold("Owned copy could not be flushed to disk") from error


def run_cleanup(archive_root: Path, source: dict, provider, *, apply=False, report=None, db_path: Path | None = None):
    """Sweep owned records, using server state to resume without a writable journal.

    Every request stands alone. A retry rechecks the server and skips copies
    already in Trash; an uncertain response never authorizes a blind retry.
    """
    summary = {"checked": 0, "eligible": 0, "held": 0, "trashed": 0, "errors": 0, "interrupted": False}

    def emit(email_id, status, reason=None):
        if report:
            report(
                {
                    "email_id": email_id,
                    "status": status,
                    "reason": reason,
                    "checked_at": datetime.now(timezone.utc).isoformat(),
                }
            )

    links = _ActiveLinks(archive_root, db_path)
    try:
        candidates = iter(iter_candidate_ids(archive_root, source, db_path=db_path))
        while True:
            try:
                email_id = next(candidates)
            except StopIteration:
                break
            summary["checked"] += 1
            mutation_started = False
            stop = False
            try:
                if provider.source_name != source["name"] or provider.account != source["account"]:
                    raise CleanupHold("Provider does not match the configured source and account")
                owned = verify_local(archive_root, source, email_id, db_path=db_path)
                try:
                    provider.verify_cleanup_account()
                except LiveLookupError:
                    stop = True
                    raise
                current = _remote_copy(provider, owned, links)
                final = verify_local(archive_root, source, email_id, db_path=db_path)
                if not _same_owned_copy(owned, final):
                    raise CleanupHold("Owned copy changed during verification")
                if apply:
                    _flush_owned_copy(archive_root, final)
                summary["eligible"] += 1
                status, reason = "eligible", None
                if apply:
                    mutation_started = True
                    result = provider.trash_message(owned.provider_id, current.thread_id)
                    if (
                        result.source_name != owned.source_name
                        or result.account != owned.account
                        or result.message_id != owned.provider_id
                        or result.thread_id != current.thread_id
                        or result.status not in {"trashed", "uncertain", "held", "denied"}
                    ):
                        status, reason = "uncertain", "Trash response did not confirm the expected server copy"
                    else:
                        status, reason = result.status, result.reason
                    if status == "held":
                        summary["eligible"] -= 1
                        summary["held"] += 1
                    elif status == "trashed":
                        summary["trashed"] += 1
                    else:
                        summary["errors"] += 1
                        stop = status == "denied"
            except (CleanupHold, IdentityLost) as error:
                summary["held"] += 1
                status, reason = "held", str(error)
            except LiveLookupError:
                summary["errors"] += 1
                status, reason = "error", "Current server account or message state could not be verified"
            except ConnectionLost as error:
                summary["errors"] += 1
                status, reason = "uncertain" if mutation_started else "error", str(error)
                stop = True
            except KeyboardInterrupt:
                summary["interrupted"] = True
                summary["errors"] += 1
                status = "uncertain" if mutation_started else "error"
                reason = "Interrupted; retry will recheck the owned copy and current server state"
                stop = True
            except Exception:
                summary["errors"] += 1
                status = "uncertain" if mutation_started else "error"
                reason = "Cleanup request outcome is unconfirmed" if mutation_started else "Cleanup verification failed"
            emit(email_id, status, reason)
            if stop:
                break
    except KeyboardInterrupt:
        summary["interrupted"] = True
    except CleanupHold as error:
        summary["errors"] += 1
        emit(None, "error", str(error))
    except Exception:
        summary["errors"] += 1
        emit(None, "error", "Archived candidates could not be read; the index may need rebuilding")
    finally:
        links.close()
    return summary
