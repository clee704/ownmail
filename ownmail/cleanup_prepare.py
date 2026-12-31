"""Confirm older owned copies against the server so that cleanup can consider them."""

from datetime import datetime, timezone
from pathlib import Path

from ownmail import sidecar
from ownmail.cleanup import match_remote
from ownmail.cleanup_verify import (
    CleanupHold,
    UnconfirmedCopy,
    confirmation,
    iter_candidate_ids,
    located,
    verify_local,
)
from ownmail.live import IdentityLost, LiveLookupError
from ownmail.providers.base import ConnectionLost


def _confirm(archive_root, source, email_id, current, db_path):
    """Record the proof if the server has the same message and no label that is missing locally."""
    try:
        verify_local(archive_root, source, email_id, db_path=db_path)
    except UnconfirmedCopy as unconfirmed:
        owned = unconfirmed.owned  # As it is now: it can change while the server answers
    else:
        return
    if current is not None:
        owned = located(owned, current.message_id, current.identity_token)
    match_remote(owned, current)
    # The owned labels are the user's, so a difference is reported and never merged.
    missing = set(current.labels) - set(owned.labels)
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
        """Compare one batch; return False when every message in it failed."""
        results = provider.read_saved_messages([owned.provider_id for owned in batch])
        settled = False
        for owned in batch:
            current = results.get(owned.provider_id, LiveLookupError("Live lookup failed"))
            if isinstance(current, Exception) and not isinstance(current, IdentityLost):
                fail(owned.email_id, "The server could not return this message")
                continue
            try:
                if isinstance(current, IdentityLost):
                    raise CleanupHold(str(current))
                _confirm(archive_root, source, owned.email_id, current, db_path)
            except OSError as error:
                fail(owned.email_id, f"The proof could not be saved: {error.strerror}")
                continue
            except CleanupHold as error:
                hold(owned.email_id, error)
            else:
                summary["confirmed"] += 1
                emit(owned.email_id, "confirmed")
            settled = True
        return settled

    try:
        if provider.source_name != source["name"] or provider.account != source["account"]:
            raise CleanupHold("Provider does not match the configured source and account")
        if not provider.reads_labels:
            raise CleanupHold("Provider does not read labels")
        provider.verify_cleanup_account()
        batch = []
        try:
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
                        raise LiveLookupError("None of the last messages could be checked")
                    batch = []
        except CleanupHold as error:
            fail(None, str(error))  # The index is damaged; the copies already read from it are not
        if batch:
            compare(batch)
    except KeyboardInterrupt:
        summary["interrupted"] = True
    except (CleanupHold, LiveLookupError, ConnectionLost) as error:
        fail(None, str(error))
    return summary
