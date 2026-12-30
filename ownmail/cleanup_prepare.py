"""Confirm older owned copies against Gmail so that cleanup can consider them."""

from datetime import datetime, timezone
from pathlib import Path

from ownmail import sidecar
from ownmail.cleanup import match_remote
from ownmail.cleanup_verify import CleanupHold, UnconfirmedCopy, confirmation, iter_candidate_ids, verify_local
from ownmail.live import LiveLookupError


def _confirm(archive_root, source, email_id, current, db_path):
    """Record the proof if Gmail has the same message and no label that is missing locally."""
    try:
        verify_local(archive_root, source, email_id, db_path=db_path)
    except UnconfirmedCopy as unconfirmed:
        owned = unconfirmed.owned  # As it is now: it can change while Gmail answers
    else:
        return
    match_remote(owned, current)
    # The owned labels are the user's, so a difference is reported and never merged.
    missing = set(current.labels) - set(owned.labels) - set(source.get("exclude_labels", ()))
    if missing:
        raise CleanupHold("Labels only on the server: " + ", ".join(sorted(missing)))
    path = Path(archive_root) / owned.filename
    metadata = sidecar.read_metadata(path)
    if metadata is None or metadata.get("labels") != list(owned.labels):
        raise CleanupHold("Owned copy changed during verification")
    metadata["confirmed"] = {**confirmation(owned), "confirmed_at": datetime.now(timezone.utc).isoformat()}
    sidecar.write_metadata(path, metadata)


def prepare_cleanup(archive_root: Path, source: dict, provider, *, report=None, db_path: Path | None = None) -> dict:
    """Confirm each owned copy that has no proof of a complete capture.

    Only sidecars change, one at a time, so a stopped run continues with the
    copies that still have no proof.
    """
    summary = {"checked": 0, "confirmed": 0, "ready": 0, "held": 0, "errors": 0, "interrupted": False}

    def emit(email_id, status, reason=None):
        if report:
            report(email_id, status, reason, summary)

    def hold(email_id, error):
        summary["held"] += 1
        emit(email_id, "held", str(error))

    def fail(email_id, reason):
        summary["errors"] += 1
        emit(email_id, "error", reason)

    def compare(batch) -> bool:
        """Compare one batch; return False when Gmail answered for none of it."""
        results = provider.read_live_messages([owned.provider_id for owned in batch])
        answered = False
        for owned in batch:
            current = results.get(owned.provider_id, LiveLookupError("Gmail live lookup failed"))
            if isinstance(current, Exception):
                fail(owned.email_id, "Gmail could not return this message")
                continue
            answered = True
            try:
                _confirm(archive_root, source, owned.email_id, current, db_path)
            except CleanupHold as error:
                hold(owned.email_id, error)
            except OSError as error:
                fail(owned.email_id, f"The proof could not be saved: {error.strerror}")
            else:
                summary["confirmed"] += 1
                emit(owned.email_id, "confirmed")
        return answered

    try:
        provider.verify_cleanup_account()
        batch = []
        for email_id in iter_candidate_ids(archive_root, source, db_path=db_path):
            summary["checked"] += 1
            try:
                verify_local(archive_root, source, email_id, db_path=db_path)
            except UnconfirmedCopy as unconfirmed:
                batch.append(unconfirmed.owned)
            except CleanupHold as error:
                hold(email_id, error)
            else:
                summary["ready"] += 1
                emit(email_id, "ready")
            if len(batch) == provider.live_batch_size:
                if not compare(batch):
                    raise LiveLookupError("Gmail returned none of the last messages")
                batch = []
        if batch:
            compare(batch)
    except KeyboardInterrupt:
        summary["interrupted"] = True
    except (CleanupHold, LiveLookupError) as error:
        fail(None, str(error))
    return summary
