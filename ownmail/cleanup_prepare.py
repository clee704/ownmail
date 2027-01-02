"""Confirm older owned copies against the server so that cleanup can consider them."""

from datetime import datetime, timezone
from itertools import islice
from pathlib import Path

from ownmail import sidecar
from ownmail.cleanup import match_remote
from ownmail.cleanup_verify import (
    CleanupHold,
    UnconfirmedCopy,
    confirmation,
    iter_candidate_ids,
    located,
    relocated,
    verify_local,
)
from ownmail.download_lock import SidecarLock
from ownmail.live import IdentityLost, LiveLookupError
from ownmail.providers.base import ConnectionLost, split_batches
from ownmail.providers.live_imap import saved_locator


def _confirm(archive_root, source, email_id, current, db_path, *, moved=False):
    """Record the proof if the server has the same message and no label that is missing locally."""
    try:
        # As it is now: it can change while the server answers
        owned, proven = verify_local(archive_root, source, email_id, db_path=db_path), True
    except UnconfirmedCopy as unconfirmed:
        owned, proven = unconfirmed.owned, False
    if proven and not moved:
        return
    if moved:
        owned = relocated(owned, current.message_id)
    elif current is not None:
        owned = located(owned, current.message_id, current.identity_token)
    match_remote(owned, current)
    # The owned labels are the user's, so a difference is reported and never merged. A move on the
    # server does not change them: a moved message needs only the folder that it was saved from.
    if not proven:
        missing = ({saved_locator(owned.saved_id)[0]} if moved else set(current.labels)) - set(owned.labels)
        if missing:
            where = "The folder it was saved from is not a label" if moved else "Labels only on the server"
            raise CleanupHold(f"{where}: " + ", ".join(sorted(missing)))
    path = Path(archive_root) / owned.filename
    with SidecarLock(Path(archive_root)):
        metadata = sidecar.read_metadata(path)
        if metadata is None or metadata.get("labels") != list(owned.labels):
            raise CleanupHold("Owned copy changed during verification")
        metadata["confirmed"] = {**confirmation(owned), "confirmed_at": datetime.now(timezone.utc).isoformat()}
        sidecar.write_metadata(path, metadata)


def _only_copy(copies, unread):
    """Return the one message that the server has in place of an absent one, or hold with the reason."""
    if unread:
        raise CleanupHold("Server copy is absent, and these folders could not be fully searched: " + ", ".join(unread))
    if not copies:
        raise CleanupHold("Server copy is absent")
    if len(copies) > 1:
        raise CleanupHold(f"Server copy is absent, and other folders have {len(copies)} copies: " + _folders(copies))
    return copies[0]


def _folders(copies):
    return ", ".join(sorted(label for copy in copies for label in copy.labels))


def prepare_cleanup(archive_root: Path, source: dict, provider, *, report=None, db_path: Path | None = None) -> dict:
    """Confirm each owned copy that has no proof of a complete capture.

    Only sidecars change, one at a time, so a stopped run continues with the
    copies that still have no proof.
    """
    summary = {"checked": 0, "confirmed": 0, "ready": 0, "held": 0, "errors": 0, "interrupted": False}

    def emit(email_id, status, reason=None):
        if email_id:
            summary["checked"] += 1
        if report:
            report(email_id, status, reason, summary)

    def hold(email_id, error):
        summary["held"] += 1
        emit(email_id, "held", str(error))

    def fail(email_id, reason):
        summary["errors"] += 1
        emit(email_id, "error", reason)

    def ready(email_id):
        summary["ready"] += 1
        emit(email_id, "ready")

    def confirm(email_id, current, *, moved=False) -> bool:
        """Confirm one message or hold it; return False when that failed."""
        try:
            if isinstance(current, IdentityLost):
                raise CleanupHold(str(current))
            _confirm(archive_root, source, email_id, current, db_path, moved=moved)
        except OSError as error:
            fail(email_id, f"The proof could not be saved: {error.strerror}")
            return False
        except CleanupHold as error:
            hold(email_id, error)
        else:
            summary["confirmed"] += 1
            emit(email_id, "confirmed", "Moved to " + _folders([current]) if moved else None)
        return True

    def compare(batch) -> bool:
        """Compare one batch; return False when every message in it failed."""
        absent, settled = [], []
        waiting = iter(batch)
        for provider_ids in split_batches(provider, [owned.provider_id for owned in batch], len(batch)):
            results = provider.read_saved_messages(provider_ids)
            for owned in islice(waiting, len(provider_ids)):
                current = results.get(owned.provider_id, LiveLookupError("Live lookup failed"))
                if isinstance(current, Exception) and not isinstance(current, IdentityLost):
                    fail(owned.email_id, "The server could not return this message")
                elif current is None and provider.follows_moves:
                    absent.append(owned)
                else:
                    settled.append(confirm(owned.email_id, current))
        return any(settled + follow(absent))

    def follow(absent, *, proven=False) -> list[bool]:
        """Confirm messages at the place that they were moved to."""
        if not absent:
            return []
        settled = []
        found = provider.find_copies([owned.raw for owned in absent], [owned.provider_id for owned in absent])
        for owned, (copies, unread) in zip(absent, found):
            if any(isinstance(copy, Exception) for copy in copies):
                fail(owned.email_id, "The server could not return a message with the same headers")
                settled.append(False)
                continue
            # Without a copy, an earlier cleanup most likely moved it. A folder that returned can have it again
            if proven and all(copy.message_id == owned.provider_id for copy in copies):
                ready(owned.email_id)
                settled.append(True)
                continue
            try:
                current = _only_copy(copies, unread)
            except CleanupHold as error:
                hold(owned.email_id, error)
                settled.append(True)
            else:
                settled.append(confirm(owned.email_id, current, moved=True))
        return settled

    try:
        if provider.source_name != source["name"] or provider.account != source["account"]:
            raise CleanupHold("Provider does not match the configured source and account")
        if not provider.reads_labels:
            raise CleanupHold("Provider does not read labels")
        provider.verify_cleanup_account()
        batch, absent = [], []
        try:
            for email_id in iter_candidate_ids(archive_root, source, db_path=db_path):
                try:
                    owned = verify_local(archive_root, source, email_id, db_path=db_path)
                except UnconfirmedCopy as unconfirmed:
                    batch.append(unconfirmed.owned)
                except CleanupHold as error:
                    hold(email_id, error)
                else:
                    if provider.follows_moves and provider.has_left(owned.provider_id):
                        absent.append(owned)
                    else:
                        ready(email_id)
                if len(absent) == provider.live_batch_size:
                    if not any(follow(absent, proven=True)):
                        raise LiveLookupError("None of the last messages could be checked")
                    absent = []
                if len(batch) == provider.live_batch_size:
                    if not compare(batch):
                        raise LiveLookupError("None of the last messages could be checked")
                    batch = []
        except CleanupHold as error:
            fail(None, str(error))  # The index is damaged; the copies already read from it are not
        follow(absent, proven=True)
        if batch:
            compare(batch)
    except KeyboardInterrupt:
        summary["interrupted"] = True
    except (CleanupHold, LiveLookupError, ConnectionLost) as error:
        fail(None, str(error))
    if provider.unread_folders and not summary["interrupted"]:
        names = ", ".join(sorted(provider.unread_folders))
        fail(
            None,
            f"Messages that were moved can be missed, because these folders could not be fully searched: {names}",
        )
    return summary
