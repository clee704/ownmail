"""Read-only local evidence required before removing a server copy."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
from contextlib import closing
from dataclasses import dataclass, field, replace
from pathlib import Path

from ownmail.credential_file import _OPEN_FLAGS
from ownmail.database import ArchiveDatabase
from ownmail.index_connection import connect_index
from ownmail.live_sync import capture_provenance
from ownmail.providers import live_imap
from ownmail.sidecar import sidecar_path

_BATCH_SIZE = 100
_UNVERIFIED = "Owned contents or complete capture metadata could not be verified"


class CleanupHold(ValueError):
    """Local evidence cannot authorize cleanup of this server copy."""


@dataclass(frozen=True)
class VerifiedCopy:
    """A freshly verified owned copy; server state still requires verification."""

    email_id: str
    filename: str
    source_name: str
    account: str
    provider_id: str
    identity: str
    content_hash: str
    labels: tuple[str, ...]
    saved_id: str  # The provider_id at the time of the download
    raw: bytes = field(repr=False)

    @property
    def moved(self) -> bool:
        """Whether provider_id names another place on the server than the one it was downloaded from."""
        return self.provider_id != self.saved_id and not live_imap.names_saved(self.provider_id, self.saved_id)


class UnconfirmedCopy(CleanupHold):
    """The owned copy is intact, but nothing proves that its labels were complete."""

    def __init__(self, owned: VerifiedCopy):
        super().__init__("Legacy capture completeness is unverified; prepare-cleanup can check it")
        self.owned = owned


@dataclass(frozen=True)
class _ArchivePaths:
    archive_dir: Path

    def get_emails_dir(self, source_name: str) -> Path:
        return self.archive_dir / "sources" / source_name


def _source(source: dict) -> tuple[str, str]:
    name, account = source.get("name"), source.get("account")
    if not isinstance(name, str) or not name or name in {".", ".."} or Path(name).name != name:
        raise CleanupHold("Source name is not a safe archive directory")
    if not isinstance(account, str) or not account:
        raise CleanupHold("Source account is unavailable")
    return name, account


def _regular(path: Path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise CleanupHold("Cleanup requires regular files without links")
    return info


def _read_regular(path: Path) -> bytes:
    before = _regular(path)
    with open(path, "rb", opener=lambda _, flags: os.open(path, flags | _OPEN_FLAGS)) as stream:
        opened = os.fstat(stream.fileno())
        if opened != before:
            raise CleanupHold("Owned file changed while opening it")
        data = stream.read()
        after = os.fstat(stream.fileno())
    current = _regular(path)
    # Reads may update access time; ownership checks depend on contents and identity.
    fields = ("st_dev", "st_ino", "st_mode", "st_nlink", "st_size", "st_mtime_ns", "st_ctime_ns")
    if any(
        getattr(before, field) != getattr(after, field) or getattr(after, field) != getattr(current, field)
        for field in fields
    ):
        raise CleanupHold("Owned file changed while reading it")
    return data


def index_path(archive_root: Path, db_path: Path | None) -> Path:
    configured = Path(db_path) if db_path is not None else archive_root / "ownmail.db"
    path = Path(os.path.abspath(configured))
    _regular(path)
    if path.parent.resolve(strict=True) != path.parent:
        raise CleanupHold("Archive index directory must not use symbolic links")
    return path


def iter_candidate_ids(archive_root: Path, source: dict, *, db_path: Path | None = None):
    """Traverse an account's index in bounded batches without holding a snapshot."""
    _, account = _source(source)
    try:
        root = Path(archive_root).resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise CleanupHold("Archive root is unavailable for cleanup") from error
    last = ""
    while True:
        try:
            path = index_path(root, db_path)
            with closing(connect_index(path.as_uri() + "?mode=ro", uri=True)) as conn:
                rows = conn.execute(
                    "SELECT email_id FROM emails WHERE account = ? AND email_id > ? ORDER BY email_id LIMIT ?",
                    (account, last, _BATCH_SIZE),
                ).fetchall()
        except (OSError, sqlite3.Error, ValueError, RuntimeError) as error:
            raise CleanupHold("Archive index is unavailable for cleanup") from error
        if not rows:
            return
        for (email_id,) in rows:
            if not isinstance(email_id, str) or not email_id:
                raise CleanupHold("Archive index contains an invalid message identity")
            yield email_id
        last = rows[-1][0]


def _owned_path(root: Path, source_name: str, filename: str) -> Path:
    relative = Path(filename)
    if relative.is_absolute() or ".." in relative.parts or relative.suffix != ".eml":
        raise CleanupHold("Owned message path is unsafe")
    expected = ("sources", source_name)
    if relative.parts[:2] != expected:
        raise CleanupHold("Owned message is outside the selected source")
    path = root
    for part in relative.parts[:-1]:
        path = path / part
        if not stat.S_ISDIR(path.lstat().st_mode):
            raise CleanupHold("Owned message directory is unavailable or linked")
    return root / relative


def confirmation(owned: VerifiedCopy) -> dict:
    """Proof that the server had the same message, with no label missing from the owned copy.

    It is kept apart from ``capture``, which also fixes the file's name.
    """
    proof = {
        "source_name": owned.source_name,
        "account": owned.account,
        "provider_id": owned.provider_id,
        "identity": owned.identity,
        "content_hash": owned.content_hash,
        "labels_complete": True,
    }
    return {**proof, "moved_from": owned.saved_id} if owned.moved else proof


def located(owned: VerifiedCopy, live_id: str, identity: str) -> VerifiedCopy:
    """Add the UIDVALIDITY, and Gmail's message ID, to an older IMAP copy whose ID has only a folder and UID."""
    if live_imap.names_saved(live_id, owned.provider_id):
        gmail = isinstance(identity, str) and re.fullmatch(r"gmail:[0-9a-f]+", identity)
        return replace(owned, provider_id=live_id, identity=identity if gmail else live_id)
    return owned


def relocated(owned: VerifiedCopy, live_id: str) -> VerifiedCopy:
    """The same IMAP copy, at another place on the server."""
    return replace(owned, provider_id=live_id, identity=live_id)


def _confirmed(owned: VerifiedCopy, proof) -> VerifiedCopy | None:
    """The copy at the place that its proof names, or None if the proof is not valid for it."""
    if not isinstance(proof, dict) or proof.get("labels_complete") is not True:
        return None
    live_id = proof.get("provider_id")
    if "moved_from" in proof:
        if not live_imap.is_message_id(live_id):
            return None
        found = relocated(owned, live_id)
    else:
        found = located(owned, live_id, proof.get("identity"))
        if found is owned and live_imap.saved_locator(owned.provider_id):
            return None  # Without a UIDVALIDITY, the proof names no single message
    valid = {key: value for key, value in proof.items() if key != "confirmed_at"} == confirmation(found)
    return found if valid else None


def _legacy_copy(email_id, filename, source, provider_id, content_hash, metadata, raw) -> VerifiedCopy:
    """Accept a copy saved before captures recorded their proof only once the server confirmed it."""
    source_name, account = _source(source)
    labels = metadata.get("labels")
    if not isinstance(labels, list) or any(not isinstance(label, str) or not label.strip() for label in labels):
        raise CleanupHold("Capture labels are malformed")
    # Mail from import or scan has a "local:" ID, which names no server message.
    imap = source.get("type") == "imap"
    if not isinstance(provider_id, str) or not (
        live_imap.saved_locator(provider_id) if imap else re.fullmatch(r"[0-9A-Za-z]+", provider_id)
    ):
        raise CleanupHold(
            f"Legacy capture completeness is unverified and the message has no {'IMAP' if imap else 'Gmail'} ID"
        )
    if email_id != ArchiveDatabase.make_email_id(account, provider_id):
        raise CleanupHold("Message ID does not match its index")
    owned = VerifiedCopy(
        email_id=email_id,
        filename=filename,
        source_name=source_name,
        account=account,
        provider_id=provider_id,
        identity=provider_id if imap else "gmail:" + provider_id,
        content_hash=content_hash,
        labels=tuple(labels),
        saved_id=provider_id,
        raw=raw,
    )
    confirmed = _confirmed(owned, metadata.get("confirmed"))
    if confirmed is None:
        raise UnconfirmedCopy(owned)
    return confirmed


def verify_local(archive_root: Path, source: dict, email_id: str, *, db_path: Path | None = None) -> VerifiedCopy:
    """Re-read indexed identity, owned contents, and durable capture metadata."""
    _, account = _source(source)
    if not isinstance(email_id, str) or not email_id or email_id.startswith("active-"):
        raise CleanupHold("An Active cache is not an owned archive copy")
    try:
        root = Path(archive_root).resolve(strict=True)
        index = index_path(root, db_path)
        with closing(connect_index(index.as_uri() + "?mode=ro", uri=True)) as conn:
            row = conn.execute(
                "SELECT filename, provider_id, content_hash, account, trashed_at, original_filename "
                "FROM emails WHERE email_id = ?",
                (email_id,),
            ).fetchone()
        if row is None:
            raise CleanupHold("Owned message is no longer indexed")
        filename, indexed_id, content_hash, indexed_account, trashed_at, original_filename = row
        if indexed_account != account:
            raise CleanupHold("Owned message belongs to another account")
        if trashed_at is not None or original_filename is not None:
            raise CleanupHold("Local Trash cannot authorize server cleanup")
        if not isinstance(filename, str) or not filename:
            raise CleanupHold("Owned message path is unavailable")
        return _verify_entry(root, source, email_id, filename, indexed_id, content_hash)
    except CleanupHold:
        raise
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, RuntimeError) as error:
        raise CleanupHold(_UNVERIFIED) from error


def verify_unindexed(archive_root: Path, source: dict, filename: str, content_hash: str, proof: dict) -> VerifiedCopy:
    """Check a file that has no index entry as verify_local would with the ID that its proof names.

    An IMAP message gets its ID with the UIDVALIDITY, so the ID cannot name another message.
    A proof with moved_from is refused: nothing else shows that its older ID is right.
    """
    _, account = _source(source)
    try:
        saved_id = proof.get("provider_id")
        if source.get("type") == "imap":
            saved_id = live_imap.composite_id(saved_id)
        email_id = ArchiveDatabase.make_email_id(account, saved_id)
        return _verify_entry(
            Path(archive_root).resolve(strict=True), source, email_id, filename, saved_id, content_hash
        )
    except CleanupHold:
        raise
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as error:
        raise CleanupHold(_UNVERIFIED) from error


def _verify_entry(root: Path, source: dict, email_id, filename, indexed_id, content_hash) -> VerifiedCopy:
    """Check the file and the sidecar of an index entry of this source's account."""
    source_name, account = _source(source)
    path = _owned_path(root, source_name, filename)
    raw = _read_regular(path)
    if hashlib.sha256(raw).hexdigest() != content_hash:
        raise CleanupHold("Owned message hash does not match its index")
    # Decoded first, as in sidecar.load_metadata: json.loads accepts more encodings in bytes
    metadata = json.loads(_read_regular(sidecar_path(path)).decode("utf-8"))
    if not isinstance(metadata, dict):
        raise CleanupHold("Capture metadata is malformed")
    provenance = capture_provenance(_ArchivePaths(root), path, raw, metadata)
    if provenance is None:
        return _legacy_copy(email_id, filename, source, indexed_id, content_hash, metadata, raw)
    if any(not label.strip() for label in metadata["labels"]):
        raise CleanupHold("Capture labels are malformed")
    capture = metadata["capture"]
    if capture["source_name"] != source_name or capture["account"] != account:
        raise CleanupHold("Capture metadata belongs to another source or account")
    expected_id = provenance[0]
    if indexed_id != expected_id or email_id != ArchiveDatabase.make_email_id(account, expected_id):
        raise CleanupHold("Capture identity does not match its index")
    if source.get("type") == "imap" and not (
        live_imap.is_message_id(capture["provider_id"])
        and (capture["identity"] == capture["provider_id"] or capture["identity"].startswith("gmail:"))
    ):
        raise CleanupHold("Capture metadata does not name one IMAP message")
    owned = VerifiedCopy(
        email_id=email_id,
        filename=filename,
        source_name=source_name,
        account=account,
        provider_id=capture["provider_id"],
        identity=capture["identity"],
        content_hash=content_hash,
        labels=tuple(metadata["labels"]),
        saved_id=capture["provider_id"],
        raw=raw,
    )
    # A capture is its own proof, so an entry here only tells where the server has the message now
    return _confirmed(owned, metadata.get("confirmed")) or owned
