"""Email archive orchestrator.

This module coordinates between providers, database, and filesystem
to backup, index, and search emails.
"""

import ctypes
import errno
import hashlib
import json
import os
import re
import signal
import sqlite3
import stat
import sys
import tempfile
import time
import unicodedata
from collections.abc import Callable, Iterable
from contextlib import ExitStack, closing, suppress
from datetime import datetime, timezone
from email.parser import BytesHeaderParser
from email.utils import parseaddr
from email.utils import parsedate_to_datetime as _parsedate_to_datetime
from pathlib import Path
from typing import Any

from ownmail import capture, roles, same_message, sidecar
from ownmail.attachment_text import AttachmentReader, CommitFailed, reader_or_new
from ownmail.config import get_db_dir, get_source_by_name, gmail_accounts
from ownmail.database import (
    DOWNLOAD_LOCK_SECONDS,
    EXPIRED,
    ArchiveDatabase,
    interruptible_batch,
    is_database_failure,
)
from ownmail.download_lock import LockHeld, SidecarLock
from ownmail.download_progress import DownloadProgress
from ownmail.durable import flush_file, flush_path
from ownmail.file_access import make_private_folder
from ownmail.index_connection import connect_index
from ownmail.keychain import KeychainStorage
from ownmail.parser import EmailParser
from ownmail.providers.base import ConnectionLost, EmailProvider, split_batches
from ownmail.terminal import printable
from ownmail.threads import refresh_threads


def read_file(path: Path) -> bytes:
    """Read a file, but nothing that could block, such as a named pipe."""
    if not stat.S_ISREG(path.stat().st_mode):
        raise OSError(None, "is not a file")
    return path.read_bytes()


def full_name(archive_dir: Path, filename: str, folders: dict[str, str]) -> str:
    """Return the absolute name of an archived file, without links in its folder. `folders` caches those."""
    folder, name = os.path.split(filename)
    if folder not in folders:
        try:
            folders[folder] = os.path.realpath(archive_dir / folder)
        except (OSError, ValueError):  # ValueError for a null character in the name
            folders[folder] = str(archive_dir / folder)
    return os.path.join(folders[folder], name)


def name_key(filename: str) -> str:
    """Return a value that is equal for names that some disk takes for one file, such as `./A.eml` and `a.eml`."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFD", os.path.normpath(filename)).casefold())


def is_same_file(path: Path, other: Path) -> bool:
    """Tell whether two names lead to one file. Raises OSError when it cannot look."""
    try:
        return os.path.samestat(path.lstat(), other.lstat())
    except (FileNotFoundError, NotADirectoryError, ValueError):  # ValueError for a null character in the name
        return False


def _name_is_free(path: Path) -> bool:
    """Tell whether nothing has this name. Path.exists would also say so when it cannot look."""
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    return False


def _rename_exclusively(path: Path, new: Path) -> bool:
    """Rename a file in one step that fails if the new name is taken. Python has no function for it.

    Returns:
        False if the system or the disk cannot do this
    """
    names = os.fsencode(path), os.fsencode(new)
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        if sys.platform == "darwin":
            result = libc.renamex_np(*names, 4)  # RENAME_EXCL
        else:
            result = libc.renameat2(-100, names[0], -100, names[1], 1)  # AT_FDCWD, RENAME_NOREPLACE
    except (AttributeError, TypeError):  # Not in this C library, or Windows
        return False
    if result == 0:
        return True
    error = ctypes.get_errno()
    if error in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP):
        return False
    raise OSError(error, os.strerror(error), str(path))


def rename_to_free_name(path: Path, new: Path) -> bool:
    """Rename a file, unless something has the new name already, which Path.rename would replace.

    If the system or the disk cannot do this in one step, a file that appears
    right after the check is still replaced.
    """
    try:
        if _rename_exclusively(path, new):
            return True
    except FileExistsError:
        return False
    if not _name_is_free(new):
        return False
    path.rename(new)
    return True


def _is_any_of(path: Path, others: Iterable[Path]) -> bool:
    """Tell whether a file is known to be one of the others."""
    try:
        return any(is_same_file(path, other) for other in others)
    except OSError:
        return False


class OutsideArchive(OSError):
    """An index entry names a file outside the folder that an action may change."""


class EmailArchive:
    """Orchestrates email backup, indexing, and search.

    This class handles:
    - Coordinating between email providers and local storage
    - File operations (atomic writes, directory structure)
    - Search and indexing via the database
    - Progress display and resumable operations
    """

    def __init__(
        self,
        archive_dir: Path,
        config: dict[str, Any] = None,
    ):
        """Initialize the email archive.

        Args:
            archive_dir: Root directory for the archive
            config: Configuration dictionary
        """
        self.archive_dir = archive_dir
        self.config = config or {}
        db_dir = get_db_dir(self.config)
        self.db = ArchiveDatabase(archive_dir, db_dir=db_dir, gmail_accounts=gmail_accounts(self.config))
        self.keychain = KeychainStorage()

        # Batch connection for fast writes
        self._batch_conn: sqlite3.Connection | None = None
        self._active_cache = None

    def _active_cache_dir(self) -> Path:
        root = self.archive_dir.resolve()
        configured = self.config.get("active_cache_dir")
        return Path(configured) if configured else root.with_name(f".{root.name}-active")

    def active_cache(self, *, create: bool = False):
        """Open the disposable cache only when it exists or a download needs it."""
        from ownmail.active_cache import ActiveCache

        cache_dir = self._active_cache_dir()
        if self._active_cache is None and (create or cache_dir.exists()):
            self._active_cache = ActiveCache(self.archive_dir, cache_dir, gmail_accounts=self.db.gmail_accounts)
        return self._active_cache

    def refresh_threads(self) -> None:
        """Recompute thread membership across owned and Active messages."""
        from ownmail.active_cache import ActiveCache

        # Opening the cache would re-parse every Active message, so a command that
        # has not opened it reads the inputs its last index rebuild stored, once
        # the cache's marker shows it belongs to this archive.
        cache = self._active_cache
        active_db = cache.db.db_path if cache else ActiveCache.stored_index(self.archive_dir, self._active_cache_dir())
        refresh_threads(self.db.db_path, active_db)

    def active_info(self, email_id: str) -> dict | None:
        """Describe the live server copy associated with a reading result."""
        from ownmail.active_search import active_info

        return active_info(self, email_id)

    def active_infos(self, index_memo=None) -> dict[str, dict]:
        """Build status metadata for one reader page."""
        from ownmail.active_search import active_infos

        return active_infos(self, index_memo)

    def active_count(self) -> int:
        """Count cached live messages, including those with an owned copy."""
        cache = self.active_cache()
        return len(cache.list_entries()) if cache else 0

    def consolidated_count(self) -> int:
        """Count ordinary reading results with verified live/archive matches merged."""
        from ownmail.active_search import archive_links

        with closing(connect_index(self.db.db_path)) as conn, conn:
            count = conn.execute("SELECT COUNT(*) FROM emails WHERE trashed_at IS NULL").fetchone()[0]
        return count + self.active_count() - len(archive_links(self))

    def get_readable_email(self, email_id: str) -> tuple | None:
        """Resolve an owned or validated cached message for read-only routes."""
        if not email_id.startswith("active-"):
            return self.db.get_email_by_id(email_id)
        cache = self.active_cache()
        try:
            entry = cache.get(email_id) if cache else None
            if not entry:
                return None
            path = cache.path(email_id)
        except (OSError, ValueError):
            return None
        return (email_id, str(path), entry["content_at"], entry["content_hash"], entry["account"], None)

    def get_emails_dir(self, source_name: str) -> Path:
        """Get emails directory for a source.

        Args:
            source_name: Source name from config.

        Returns:
            Path to emails directory
        """
        return self.archive_dir / "sources" / source_name

    def _is_inside(self, path: Path, *, in_trash: bool = False) -> bool:
        """Tell whether a path leads into the archive, or into its trash folder, once links are followed.

        The archive itself may be reached through a link. Its trash folder may not be one.
        """
        folder = self.archive_dir.resolve()
        if in_trash:
            folder /= self.trash_dir.name
        try:
            resolved = path.resolve()
            # A disk that ignores case can give the folder another name.
            return resolved.is_relative_to(folder) or any(
                is_same_file(name, folder) for name in (resolved, *resolved.parents)
            )
        except (OSError, RuntimeError, ValueError):  # A link loop, or a null character in the name
            return False

    def _owned_path(self, filename: str | None, *, in_trash: bool = False) -> Path:
        """Return the path of an indexed file, which may be missing, for an action that moves or removes it.

        A name that a file is about to get must pass too: a link or a folder can have it already.

        The index can be damaged or planted, so its name alone does not decide which file that is.
        Every archived message ends in .eml, and no index, lock or label file does.

        Args:
            filename: Name from the index
            in_trash: Require the trash folder of the archive

        Raises:
            OutsideArchive: The name is not relative, or it, its folder or what it links to is elsewhere, or it is not a message file
        """
        if (
            isinstance(filename, str)
            and filename.lower().endswith(".eml")
            and "\0" not in filename  # Windows resolves such a name without an error
            and not Path(filename).anchor  # ownmail stores only relative names
        ):
            path = self.archive_dir / filename
            # The folder counts too, because removing or moving a link changes the folder that holds it.
            if (
                self._is_inside(path.parent, in_trash=in_trash)
                and self._is_inside(path, in_trash=in_trash)
                and not path.is_dir()
            ):
                return path
        raise OutsideArchive(f"The index names no message file inside the {'trash folder' if in_trash else 'archive'}")

    def _other_entries(self, conn: sqlite3.Connection, email_id: str, filename: str) -> list[Path]:
        """List the files of other messages that have this name, perhaps with other case or through a linked folder.

        Call it under the write lock. It does not find an entry whose own file is a
        link to this one, because that would need a look at every file of the archive.
        """
        folders = {}
        key = name_key(full_name(self.archive_dir, filename, folders))
        # LIKE ignores only the case of ASCII letters, so any other name is compared below.
        # The end of a planted name is enough, because LIKE refuses a pattern that is very long.
        pattern = f"%{re.sub(r'[^ -~]', '%', os.path.basename(filename)[-255:])}%"
        names = (
            name.decode("utf-8", "surrogateescape")  # Not os.fsdecode, which refuses some bytes on Windows
            for (name,) in conn.execute(
                """SELECT CAST(filename AS BLOB) FROM emails
                   WHERE email_id != ? AND (filename LIKE ? OR filename GLOB '*[^ -~]*')""",
                (email_id, pattern),
            )
        )
        return [
            self.archive_dir / name for name in names if name_key(full_name(self.archive_dir, name, folders)) == key
        ]

    def _require_sole_entry(self, conn: sqlite3.Connection, email_id: str, filename: str) -> None:
        """Refuse a file that another message names too.

        Raises:
            OSError: Another entry names the file, or it cannot be looked at
        """
        path = self.archive_dir / filename
        if any(is_same_file(path, other) for other in self._other_entries(conn, email_id, filename)):
            raise OSError("Another message in the index has the same file")

    def _require_content(self, conn: sqlite3.Connection, email_id: str, path: Path) -> None:
        """Refuse a file at the original place of a message unless an interrupted move left the message there.

        Raises:
            OSError: The file is missing, or its content is not known to be that of the message
        """
        if not path.is_file():
            raise FileNotFoundError("The message file is missing")
        (recorded,) = conn.execute("SELECT content_hash FROM emails WHERE email_id = ?", (email_id,)).fetchone()
        if not recorded:
            raise OSError("The message file is not in Trash, and no stored hash can confirm the file at its old place")
        if hashlib.sha256(path.read_bytes()).hexdigest() != recorded:
            raise OSError("The message file is not in Trash, and the file at its old place has other content")

    def _local_label_metadata(self, email_id: str) -> tuple[Path, dict]:
        """Read owned metadata without replacing an unreadable sidecar."""
        row = self.db.get_email_by_id(email_id)
        try:
            filepath = self._owned_path(row[1]) if row else None
            available = filepath is not None and filepath.is_file()
        except OSError as error:
            raise FileNotFoundError("Archived message file is unavailable.") from error
        if not available:
            raise FileNotFoundError("Archived message file is unavailable.")

        # Scan and rebuild associate metadata with the tracked path, including aliases.
        metadata_path = sidecar.sidecar_path(filepath)
        try:
            metadata_stat = metadata_path.lstat()
        except FileNotFoundError:
            metadata = {"version": sidecar.SIDECAR_VERSION, "labels": self.db.get_labels_for_email(email_id)}
        else:
            if not stat.S_ISREG(metadata_stat.st_mode):
                raise ValueError("Label metadata must be a regular file in the archive.")
            metadata = sidecar.read_metadata(filepath)
            if metadata is None or not isinstance(metadata.get("labels"), list):
                raise ValueError("Label metadata is unreadable or malformed.")
        if any(not isinstance(label, str) or not label.strip() for label in metadata["labels"]):
            raise ValueError("Label metadata is unreadable or malformed.")
        return filepath, metadata

    def get_local_labels(self, email_id: str) -> list[str]:
        """Return an owned message's exact labels, preferring its sidecar."""
        _filepath, metadata = self._local_label_metadata(email_id)
        return list(dict.fromkeys(metadata["labels"]))

    def set_local_labels(self, email_id: str, labels: list[str]) -> bool:
        """Save owned labels; return False if their index needs rebuilding."""
        if not isinstance(labels, list) or any(not isinstance(label, str) or not label.strip() for label in labels):
            raise ValueError("Labels must be a list of nonblank strings.")
        if any(label in roles.EPHEMERAL_LABELS for label in labels):
            raise ValueError("The label 'UNREAD' is not supported.")

        with SidecarLock(self.archive_dir):
            filepath, metadata = self._local_label_metadata(email_id)
            metadata["labels"] = list(dict.fromkeys(labels))
            sidecar.write_metadata(filepath, metadata)
        try:
            self.db.set_labels_for_email(email_id, metadata["labels"])
        except sqlite3.Error:
            return False
        return True

    @property
    def trash_dir(self) -> Path:
        """Get the trash directory path."""
        return self.archive_dir / "trash"

    # -------------------------------------------------------------------------
    # Trash operations
    # -------------------------------------------------------------------------

    def trash_email(self, email_id: str) -> bool:
        """Move an email to trash.

        Moves the .eml file to trash/ and updates the database.

        Returns:
            True if successful, False if email not found

        Raises:
            OSError: The file is not inside the archive, or belongs to another message too, so nothing changed
        """
        trash_filename = f"{self.trash_dir.name}/{email_id}.eml"

        def change(conn):
            original_filename = self.db.trash_email(email_id, trash_filename, conn=conn)
            return None if original_filename is None else (original_filename, trash_filename)

        return self._move_with_entry(email_id, change, to_trash=True)

    def restore_email(self, email_id: str) -> bool:
        """Restore an email from trash.

        Moves the .eml file back to its original location.

        Returns:
            True if successful, False if email not found/not trashed

        Raises:
            OSError: The file is missing or belongs to another message too, or it or its
                original location is not inside the archive, so nothing changed
        """
        return self._move_with_entry(email_id, lambda conn: self.db.restore_email(email_id, conn=conn))

    def _move_with_entry(
        self,
        email_id: str,
        change: Callable[[sqlite3.Connection], tuple[str, str] | None],
        *,
        to_trash: bool = False,
    ) -> bool:
        """Move a message to the name that a change of its index entry gives it.

        Both happen under the write lock, so verify never takes the file for missing.
        If another file or message has the new name, the message goes to a new folder beside it.

        Args:
            email_id: Email ID of the message
            change: Updates the entry and returns its old and new filename, or
                None if there is nothing to move
            to_trash: Require the new name in the trash folder, and accept a missing file

        Returns:
            True if the entry changed

        Raises:
            OSError: The file must not or cannot move, so nothing changed
        """
        moved = False
        folder = None
        # The sidecar lock outlives the commit, so a label edit finds message, sidecar and entry at one place
        with ExitStack() as held:
            try:
                with self.db.writing() as conn:
                    names = change(conn)
                    if not names:
                        return False
                    held.enter_context(SidecarLock(self.archive_dir))
                    src, dst = self._owned_path(names[0]), self._owned_path(names[1], in_trash=to_trash)
                    found = src.exists()
                    if not found and not to_trash:
                        self._require_content(conn, email_id, dst)
                    self._require_sole_entry(conn, email_id, names[0] if found else names[1])
                    make_private_folder(dst.parent)
                    if src != dst and found:
                        # Another message can have the new name although its file is missing
                        if self._other_entries(conn, email_id, names[1]) or not rename_to_free_name(src, dst):
                            folder = tempfile.mkdtemp(prefix="moved_", dir=dst.parent)  # Always an absolute name
                            dst = dst.parent / os.path.basename(folder) / dst.name
                            filename = str(dst.relative_to(self.archive_dir))
                            conn.execute("UPDATE emails SET filename = ? WHERE email_id = ?", (filename, email_id))
                            src.rename(dst)
                        moved = True
            except BaseException:
                if moved:  # The entry kept its old name
                    rename_to_free_name(dst, src)
                if folder:
                    with suppress(OSError):  # Not empty, if the message could not go back
                        os.rmdir(folder)
                raise
            # The label sidecar, if any, travels with its message
            src_sidecar = sidecar.sidecar_path(src)
            if src_sidecar.exists():
                src_sidecar.rename(sidecar.sidecar_path(dst))
        return True

    def permanently_delete_emails(self, email_ids: list[str], *, expired_days: int | None = None) -> int:
        """Permanently delete emails that are in the trash (files + DB records).

        Any other email stays, as does one whose file is not in the trash folder,
        belongs to another message too, or cannot be removed. Those last three
        are printed, also when the run ends early. An error of the whole database
        ends it.

        Each entry goes in one transaction with its files. If the run stops after
        a file is removed, the entry is still in the trash, and the next run
        removes it although its file is gone.

        Args:
            email_ids: Email IDs to delete
            expired_days: Keep an email that is in the trash for fewer days by now,
                because it was restored and trashed again after the caller listed it

        Returns:
            Number of emails deleted
        """
        deleted, untried = 0, len(email_ids)
        kept, incomplete = [], []
        query = "SELECT filename FROM emails WHERE email_id = ? AND trashed_at IS NOT NULL"
        cutoff = ()
        if expired_days is not None:
            query, cutoff = f"{query} AND {EXPIRED}", (f"-{expired_days}",)
        try:
            for email_id in email_ids:
                untried -= 1
                file_gone = False
                try:
                    with self.db.writing() as conn:
                        row = conn.execute(query, (email_id, *cutoff)).fetchone()
                        if not row:
                            continue
                        with SidecarLock(self.archive_dir):  # A label edit must not write the sidecar again
                            filepath = self._owned_path(row[0], in_trash=True)
                            self._require_sole_entry(conn, email_id, row[0])
                            if self.db.permanently_delete_emails([email_id], conn=conn) != 1:
                                raise sqlite3.IntegrityError("The index did not remove the entry")
                            filepath.unlink(missing_ok=True)
                            file_gone = True
                            sidecar.sidecar_path(filepath).unlink(missing_ok=True)
                except BaseException as error:
                    (incomplete if file_gone else kept).append(f"{email_id}: {str(error) or 'interrupted'}")
                    if not isinstance(error, (OSError, LockHeld, sqlite3.Error)):  # Such as Ctrl-C
                        raise
                    if is_database_failure(error):
                        break
                else:
                    deleted += 1
        finally:
            for title, lines in (
                ("Not deleted from trash", kept),
                ("Message file deleted, but still listed in trash until the next deletion", incomplete),
            ):
                if lines:
                    print(f"⚠️ {title}: {len(lines)} email(s)", flush=True)
                    for line in lines[:5]:
                        print(f"  {printable(line)}", flush=True)
                    if len(lines) > 5:
                        print(f"  ... and {len(lines) - 5} more", flush=True)
            if untried:
                print(f"⚠️ Stopped early. Deleted: {deleted}. Not tried: {untried} email(s)", flush=True)
        return deleted

    def empty_trash(self, expired_only: bool = False, days: int = 30) -> int:
        """Empty the trash.

        Args:
            expired_only: If True, only delete emails trashed > N days ago
            days: Expiry threshold (default 30)

        Returns:
            Number of emails deleted
        """
        expired_days = days if expired_only else None
        email_ids = self.db.get_trashed_ids(expired_days)
        if not email_ids:
            return 0

        count = self.permanently_delete_emails(email_ids, expired_days=expired_days)
        try:
            self.trash_dir.rmdir()
        except OSError:
            pass  # Not empty, or not there
        return count

    def auto_expire_trash(self, days: int = 30) -> int:
        """Delete emails that have been in trash longer than N days.

        Returns:
            Number of emails expired
        """
        return self.empty_trash(expired_only=True, days=days)

    # -------------------------------------------------------------------------
    # Backup
    # -------------------------------------------------------------------------

    def _labels_for_capture(self, source_name: str, labels: Iterable[str]) -> list[str]:
        """Choose newly owned labels without changing provider state or saved snapshots."""
        source = get_source_by_name(self.config, source_name) or {}
        excluded = frozenset(source.get("exclude_labels", ()))
        return [label for label in labels if label not in excluded]

    def uid_validity(self, account: str) -> dict[str, str]:
        """The UIDVALIDITY that the short "folder:uid" IDs of each IMAP folder belong to."""
        stored = self.db.get_sync_state(account, "uid_validity")
        if stored:
            return json.loads(stored)
        # Earlier versions kept it only with the position of the last download
        cursor = capture.load(self.db.get_sync_state(account, "sync_state")).cursor
        try:
            folders = json.loads(cursor or "{}")
            return {name: state["uidvalidity"] for name, state in folders.items() if state.get("uidvalidity")}
        except (json.JSONDecodeError, AttributeError):
            return {}

    def keep_uid_validity(self, account: str, conn: sqlite3.Connection | None = None) -> dict[str, str]:
        """Return uid_validity, stored apart from the sync state.

        Call this before the sync state is replaced or deleted: in an archive
        from an earlier version, nothing else tells what the IDs refer to.
        """
        uid_validity = self.uid_validity(account)
        if uid_validity:
            with self.db.writing(conn) as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO sync_state (key, value) VALUES (?, ?)",
                    (f"{account}/uid_validity", json.dumps(uid_validity)),
                )
        return uid_validity

    def backup(
        self,
        provider: EmailProvider,
        since: str | None = None,
        until: str | None = None,
        verbose: bool = False,
        progress: DownloadProgress | None = None,
        active_downloads: bool | None = None,
    ) -> dict:
        """Backup emails from a provider.

        Args:
            provider: Authenticated email provider
            since: Only backup emails after this date (YYYY-MM-DD)
            until: Only backup emails before this date (YYYY-MM-DD)
            verbose: Show detailed progress output
            progress: Optional reporter for web download status
            active_downloads: Enable live synchronization only when explicitly True

        Returns:
            Dictionary with success_count, error_count, interrupted
        """
        if active_downloads is True:
            from ownmail.live_sync import sync_live

            return sync_live(self, provider, since=since, until=until, progress=progress)
        account = provider.account
        if progress:
            progress.set_phase("checking", provider.source_name)
        emails_dir = self.get_emails_dir(provider.source_name)
        make_private_folder(emails_dir)

        # Get downloaded IDs for this account
        if verbose:
            print("[verbose] Loading downloaded IDs from database...", flush=True)
        downloaded_ids = self.db.get_downloaded_ids(account)
        # Also load content hashes for content-based dedup
        # (handles provider_id format changes, e.g. INBOX:uid → [Gmail]/All Mail:uid)
        downloaded_hashes = self.db.get_downloaded_content_hashes(account)
        # A copy counts only as long as the archive has its message
        copies = self.db.get_archived_copies(account)
        downloaded_ids.update(mid for mid, content_hash in copies.items() if content_hash in downloaded_hashes)
        if verbose:
            print(f"[verbose] Found {len(downloaded_ids)} previously downloaded IDs", flush=True)

        # Get sync state (key depends on provider type)
        sync_key = "sync_state" if provider.name == "imap" else "history_id"
        if verbose:
            print("[verbose] Getting sync state...", flush=True)
        sync_state = self.db.get_sync_state(account, sync_key)
        if verbose:
            print(f"[verbose] Sync state: {printable(sync_state)}", flush=True)

        uid_validity = self.keep_uid_validity(account) if provider.name == "imap" else {}
        provider.uid_validity = dict(uid_validity)

        # Get new message IDs (with optional date filter)
        print("Checking for new emails...", flush=True)
        if verbose:
            print("[verbose] Calling provider.get_new_message_ids()...", flush=True)
        try:
            new_ids, new_state = provider.get_new_message_ids(sync_state, since=since, until=until)
        except KeyboardInterrupt:
            print("\nBackup cancelled.")
            if progress:
                progress.fail("interrupted")
            return {"success_count": 0, "error_count": 0, "interrupted": True, "failed_ids": []}
        if verbose:
            print(f"[verbose] Provider returned {len(new_ids)} message IDs", flush=True)

        # Before the first download, because a run that stops early stores no sync state
        if provider.uid_validity != uid_validity:
            self.db.set_sync_state(account, "uid_validity", json.dumps(provider.uid_validity))
        if provider.name == "imap":
            # Each rebuild of a folder records its copies again
            self.db.delete_archived_copies(account, [mid for mid in copies if provider.is_outdated(mid)])

        # Like any other error, this keeps the stored sync state for the next run
        unchecked = len(provider.unchecked_folders) if provider.name == "imap" else 0
        if unchecked and progress:
            progress.fail("checking", errors=unchecked)

        # Filter out already downloaded
        new_ids = [mid for mid in new_ids if mid not in downloaded_ids]

        if not new_ids and unchecked:
            print("\nNo new emails in the folders that could be checked.")
            return {"success_count": 0, "error_count": unchecked, "interrupted": False, "failed_ids": []}

        if not new_ids:
            print("\n✓ No new emails to download. Archive is up to date!")
            # Only update sync state if NOT using date filters (full sync)
            # Date-filtered runs are partial syncs, don't update history_id
            if not since and not until:
                # A full scan returns no state of its own
                new_state = new_state or provider.get_current_sync_state()
                if new_state:
                    self.db.set_sync_state(account, sync_key, new_state)
            return {"success_count": 0, "error_count": 0, "interrupted": False, "failed_ids": []}

        print(f"\nFound {len(new_ids)} new emails to download")
        print("(Press Ctrl-C to stop - progress is saved, you can resume anytime)\n")

        success_count = 0
        error_count = unchecked
        interrupted = False
        start_time = time.time()
        last_commit_count = 0
        COMMIT_INTERVAL = 10

        # Handle Ctrl-C gracefully
        def signal_handler(signum, frame):
            nonlocal interrupted
            if interrupted:
                print("\n\nForce quit.")
                sys.exit(1)
            interrupted = True
            print("\n\n⏸ Stopping after current email... (Ctrl-C again to force quit)")
            attachments.interrupt()

        last_rate = 0.0
        last_eta_str = "..."

        # Check if provider supports batch downloads
        # Use download_batch_size property (int) as the signal — avoids
        # false positives from MagicMock which creates attributes on access.
        batch_size = getattr(provider, "download_batch_size", None)
        if not isinstance(batch_size, int) or batch_size < 1:
            batch_size = 1
        has_batch = batch_size > 1 and hasattr(provider, "download_messages_batch")

        # Track failed message IDs for reporting
        failed_ids: list[str] = []
        batches = split_batches(provider, new_ids, batch_size)
        lost: ConnectionLost | None = None

        if progress:
            progress.set_phase("downloading")
        attachments = AttachmentReader()
        original_handler = signal.signal(signal.SIGINT, signal_handler)
        try:
            # Use shared connection for batching
            self._batch_conn = connect_index(self.db.db_path, timeout=DOWNLOAD_LOCK_SECONDS)
            self._batch_conn.execute("PRAGMA journal_mode = WAL")
            self._batch_conn.execute("PRAGMA synchronous = NORMAL")

            i = 0
            while i < len(new_ids) and not interrupted:
                try:
                    batch_ids = next(batches)
                except ConnectionLost as e:  # While asking for sizes
                    lost, batch_ids = e, []

                # Show progress
                if success_count > 0 and last_rate > 0:
                    print(
                        f"\r\033[K  [{i + 1}/{len(new_ids)}] {last_rate:.1f}/s | ETA {last_eta_str:>5} | downloading batch...",
                        end="",
                        flush=True,
                    )
                else:
                    print(f"\r\033[K  [{i + 1}/{len(new_ids)}] downloading...", end="", flush=True)

                # Download batch with error handling
                batch_results = {}
                batch_errors = {}
                if has_batch and len(batch_ids) > 1:
                    try:
                        batch_results = provider.download_messages_batch(batch_ids)
                    except ConnectionLost as e:
                        lost = e
                        batch_results = e.results
                    except Exception as e:
                        # Entire batch failed - mark all IDs as failed and continue
                        error_msg = str(e)
                        print(f"\n  Batch download failed: {printable(error_msg)}")
                        for msg_id in batch_ids:
                            batch_results[msg_id] = (None, [], error_msg)
                            failed_ids.append(msg_id)
                        error_count += len(batch_ids)
                        if progress:
                            progress.fail_exception(e, errors=len(batch_ids))
                        i += len(batch_ids)
                        continue
                else:
                    # Fallback to sequential for single items or non-batch providers
                    for msg_id in batch_ids:
                        try:
                            raw_data, labels = provider.download_message(msg_id)
                            batch_results[msg_id] = (raw_data, labels, None)
                        except ConnectionLost as e:
                            lost = e
                            break
                        except Exception as e:
                            batch_results[msg_id] = (None, [], str(e))
                            batch_errors[msg_id] = e

                # Process batch results
                for j, msg_id in enumerate(batch_ids):
                    if interrupted:
                        break

                    current_idx = i + j + 1
                    result = batch_results.get(msg_id)
                    if result is None and lost:
                        continue  # Counted after the batch

                    if result is None or result[0] is None:
                        error_msg = result[2] if result else "Unknown error"
                        # The Gmail API answers 404 for a deleted message. Other servers
                        # can put the same words into any error.
                        if str(error_msg).startswith("<HttpError 404 "):
                            print(
                                f"\r\033[K  [{current_idx}/{len(new_ids)}] skipped {printable(msg_id)} (deleted from server)",
                                end="",
                                flush=True,
                            )
                            if progress:
                                progress.advance(skipped=1)
                            continue
                        print(f"\n  Error downloading {printable(msg_id)}: {printable(error_msg)}")
                        if msg_id not in failed_ids:
                            failed_ids.append(msg_id)
                        error_count += 1
                        if progress:
                            if msg_id in batch_errors:
                                progress.fail_exception(batch_errors[msg_id], errors=1)
                            else:
                                progress.fail("download", errors=1)
                        continue

                    raw_data, labels, _ = result

                    # Content-based dedup: skip if we already have this exact email
                    # (handles provider_id format changes across scan methods)
                    content_hash = hashlib.sha256(raw_data).hexdigest()
                    if content_hash in downloaded_hashes:
                        # Until the whole run succeeds, each run lists this ID again
                        self.db.add_archived_copy(account, msg_id, content_hash, self._batch_conn)
                        self._batch_conn.commit()
                        success_count += 1
                        if progress:
                            progress.advance(skipped=1)
                        i_skipped = i + j + 1
                        if success_count > 0:
                            elapsed = time.time() - start_time
                            last_rate = success_count / elapsed if elapsed > 0 else 0
                        print(
                            f"\r\033[K  [{i_skipped}/{len(new_ids)}] {last_rate:.1f}/s | skipped (already downloaded)",
                            end="",
                            flush=True,
                        )
                        continue

                    # Save to file. Until the commit, no other command can register it.
                    try:
                        parsed = self._parse_for_index(raw_data, msg_id, self._batch_conn, attachments)
                    except KeyboardInterrupt:
                        break  # Not saved, so the next run downloads it again
                    except CommitFailed as failure:
                        raise failure.__cause__ from None
                    if not self._batch_conn.in_transaction:
                        self._batch_conn.execute("BEGIN IMMEDIATE")
                    filepath, email_date = self._save_email(raw_data, msg_id, emails_dir, self._batch_conn)

                    if filepath:
                        # The row marks the capture complete, so the message and the
                        # required label sidecar must be on disk first; a missing row keeps a failed save
                        # retryable on the next backup.
                        try:
                            size_bytes = filepath.stat().st_size
                            labels = self._labels_for_capture(provider.source_name, labels or [])
                            sidecar.write_labels(filepath, labels)
                            flush_path(filepath.parent)
                        except OSError as e:
                            self._batch_conn.commit()  # The next download can take long
                            print(f"\n  Error saving labels for {printable(msg_id)}: {printable(e)}")
                            failed_ids.append(msg_id)
                            error_count += 1
                            if progress:
                                progress.fail_exception(e, context="archive", errors=1)
                            continue
                        size_str = self._format_size(size_bytes)

                        # Compute stable email_id from account + provider_id
                        email_id = ArchiveDatabase.make_email_id(account, msg_id)

                        # Creates the row in the emails table
                        self.db.mark_downloaded(
                            email_id=email_id,
                            provider_id=msg_id,
                            filename=str(filepath.relative_to(self.archive_dir)),
                            content_hash=content_hash,
                            account=account,
                            conn=self._batch_conn,
                            email_date=email_date,
                        )

                        # Index the email (updates the row with parsed metadata + FTS)
                        indexed = self._index_email(email_id, filepath, raw_data, skip_delete=True, parsed=parsed)

                        # Store labels even when parsing failed.
                        if labels:
                            rowid_row = self._batch_conn.execute(
                                "SELECT rowid, email_date FROM emails WHERE email_id = ?", (email_id,)
                            ).fetchone()
                            if rowid_row:
                                for label in labels:
                                    self._batch_conn.execute(
                                        "INSERT OR IGNORE INTO email_labels (email_rowid, label, email_date) VALUES (?, ?, ?)",
                                        (rowid_row[0], label, rowid_row[1]),
                                    )

                        downloaded_hashes.add(content_hash)
                        if indexed:
                            # Set indexed_hash to mark as indexed
                            self._batch_conn.execute(
                                "UPDATE emails SET indexed_hash = ? WHERE email_id = ?", (content_hash, email_id)
                            )
                            success_count += 1
                            if progress:
                                progress.advance(downloaded=1)
                        else:
                            # The saved copy stays recorded even if the server copy
                            # later disappears; a NULL indexed_hash lets rebuild add it
                            # to search.
                            print(f"  Run 'ownmail rebuild' to add {printable(msg_id)} to search")
                            failed_ids.append(msg_id)
                            error_count += 1
                            if progress:
                                progress.fail("message_index", errors=1)

                        # Commit periodically
                        if success_count - last_commit_count >= COMMIT_INTERVAL:
                            self._batch_conn.commit()
                            last_commit_count = success_count

                        # Update progress stats
                        elapsed = time.time() - start_time
                        last_rate = success_count / elapsed if elapsed > 0 else 0
                        remaining = len(new_ids) - current_idx
                        eta = remaining / last_rate if last_rate > 0 else 0
                        last_eta_str = self._format_eta(eta, current_idx)

                        print(
                            f"\r\033[K  [{current_idx}/{len(new_ids)}] {last_rate:.1f}/s | ETA {last_eta_str:>5} | {size_str:>7}",
                            end="",
                            flush=True,
                        )
                    else:
                        self._batch_conn.commit()
                        error_count += 1
                        if progress:
                            progress.fail("storage", errors=1)

                if lost:
                    remaining = [msg_id for msg_id in new_ids[i:] if msg_id not in batch_results]
                    print(f"\n  Download stopped, {len(remaining)} emails left: {printable(lost)}")
                    failed_ids.extend(remaining)
                    error_count += len(remaining)
                    if progress:
                        progress.fail_exception(lost, errors=len(remaining))
                    break

                i += len(batch_ids)

        except Exception as error:
            if progress:
                progress.fail_exception(error, context="archive", errors=1)
            raise
        finally:
            try:
                if self._batch_conn is not None:
                    with closing(self._batch_conn):
                        self._batch_conn.commit()
            finally:
                self._batch_conn = None
                attachments.finish()
                signal.signal(signal.SIGINT, original_handler)

        if interrupted and progress:
            progress.fail("interrupted")

        # Update sync state only when ALL conditions are met:
        # 1. Not interrupted
        # 2. No date filters (full sync)
        # 3. No errors (all messages downloaded successfully)
        # This ensures history_id marks a complete sync point
        if not interrupted and not since and not until and error_count == 0:
            if not new_state:
                try:
                    new_state = provider.get_current_sync_state()
                except ConnectionLost as e:
                    print(f"\n  The next download will check all mail again: {printable(e)}")
                    error_count += 1
                    if progress:
                        progress.fail_exception(e, errors=1)
            if new_state:
                self.db.set_sync_state(account, sync_key, new_state)

        return {
            "success_count": success_count,
            "error_count": error_count,
            "interrupted": interrupted,
            "failed_ids": failed_ids,
        }

    # -------------------------------------------------------------------------
    # Import / Scan (externally-sourced .eml files)
    # -------------------------------------------------------------------------

    @staticmethod
    def _local_provider_id(email_msg, raw_data: bytes) -> str:
        """Derive a provider_id for an externally-sourced .eml file.

        Uses the Message-ID header when present, falling back to a content
        hash when it is missing or holds raw 8-bit bytes. The 'local:' prefix
        keeps these ids from ever colliding with gmail/imap provider ids.
        """
        message_id = email_msg.get("Message-ID") or ""
        # Raw bytes make this a Header, whose text shows every such byte as
        # U+FFFD, so two different messages could look like duplicates.
        if isinstance(message_id, str) and message_id.strip():
            return f"local:{message_id.strip()}"
        return f"local:sha256:{hashlib.sha256(raw_data).hexdigest()}"

    @staticmethod
    def _derive_account_from_from_header(email_msg) -> str:
        """Default account for an imported email: the address in its own From header."""
        sender = email_msg.get("From", "")
        # A sender with raw 8-bit bytes is a Header, which some supported
        # Python versions cannot parse and the others return no address for.
        _, addr = parseaddr(sender) if isinstance(sender, str) else ("", "")
        return addr.lower() if addr else "unknown"

    @staticmethod
    def _is_already_tracked(conn: sqlite3.Connection, provider_id: str, account: str) -> bool:
        return (
            conn.execute(
                "SELECT 1 FROM emails WHERE provider_id = ? AND account = ?",
                (provider_id, account),
            ).fetchone()
            is not None
        )

    def _untracked_provider_id(
        self, conn: sqlite3.Connection, provider_id: str, account: str, raw_data: bytes
    ) -> str | None:
        """The ID to import a message under, or None if the archive has a copy.

        A different message can reuse a Message-ID. It is then identified by
        its contents as well, so that it is kept too.
        """
        row = conn.execute(
            "SELECT filename, content_hash FROM emails WHERE provider_id = ? AND account = ?",
            (provider_id, account),
        ).fetchone()
        if row is None:
            return provider_id
        if row[1] == hashlib.sha256(raw_data).hexdigest():
            return None
        fingerprint = same_message.fingerprint(raw_data)
        try:
            if same_message.fingerprint(read_file(self.archive_dir / row[0])) == fingerprint:
                return None
        except (OSError, ValueError):
            pass  # Nothing shows that the messages are the same
        provider_id = f"{provider_id}:sha256:{fingerprint}"
        return None if self._is_already_tracked(conn, provider_id, account) else provider_id

    @staticmethod
    def _parse_for_index(
        raw_data: bytes, name: object, conn: sqlite3.Connection, reader: AttachmentReader | None
    ) -> dict | None:
        """Parse a message with the text of its attachments, or return None if that fails.

        Call it before taking the write lock: attachments can take seconds, and
        other commands wait for the lock. Earlier work on conn is committed first.
        """
        try:
            with reader_or_new(reader) as attachments:
                return EmailParser.parse_file(
                    content=raw_data, read_attachment=attachments.for_message(name, conn.commit)
                )
        except Exception:
            return None  # Indexing parses again and reports the error

    def _register_and_index(
        self,
        filepath: Path,
        raw_data: bytes,
        provider_id: str,
        account: str,
        conn: sqlite3.Connection,
        fallback_date: str | None = None,
        parsed: dict | None = None,
    ) -> str:
        """Register a file already at its final archive location and index it.

        parsed is the result of _parse_for_index; without it, attachment contents
        are left out of search.

        Returns:
            "imported" or "duplicate"
        """
        if self._is_already_tracked(conn, provider_id, account):
            return "duplicate"

        content_hash = hashlib.sha256(raw_data).hexdigest()
        email_msg = BytesHeaderParser().parsebytes(raw_data)
        msg_date_utc = self._parse_email_datetime(email_msg)
        email_date = msg_date_utc.strftime("%Y-%m-%dT%H:%M:%S+00:00") if msg_date_utc else fallback_date

        email_id = ArchiveDatabase.make_email_id(account, provider_id)

        self.db.mark_downloaded(
            email_id=email_id,
            provider_id=provider_id,
            filename=str(filepath.relative_to(self.archive_dir)),
            content_hash=content_hash,
            account=account,
            conn=conn,
            email_date=email_date,
        )

        parsed = parsed or EmailParser.parse_file(content=raw_data)
        self.db.index_email(
            email_id=email_id,
            subject=parsed["subject"],
            sender=parsed["sender"],
            recipients=parsed["recipients"],
            date_str=parsed["date_str"],
            body=parsed["body"],
            snippet=parsed["snippet"],
            attachments=parsed["attachments"],
            labels=sidecar.read_labels(filepath),
            conn=conn,
            skip_delete=True,
            email_date=email_date,
            thread_inputs=parsed["thread_inputs"],
        )
        conn.execute(
            "UPDATE emails SET indexed_hash = ? WHERE email_id = ?",
            (content_hash, email_id),
        )
        return "imported"

    def import_email(
        self,
        filepath: Path,
        account: str | None = None,
        move: bool = False,
        conn: sqlite3.Connection | None = None,
        attachments: AttachmentReader | None = None,
    ) -> str:
        """Import a single external .eml file into the archive.

        Copies (or moves) the file into the standard archive layout, without
        replacing a file there, derives a provider_id as local:{Message-ID}
        (falling back to local:sha256:{content_hash} when Message-ID is missing
        or holds raw 8-bit bytes, and adding the contents to the ID when another
        message already uses that Message-ID), and registers + indexes it in the
        database.

        Args:
            filepath: Path to the source .eml file
            account: Account to associate the email with. Defaults to the
                address in the email's own From header.
            move: Delete the source file after a successful import (default: copy)
            conn: Optional shared connection for batching
            attachments: Optional shared reader for batching

        Returns:
            "imported", "duplicate", or "error"
        """
        try:
            raw_data = filepath.read_bytes()
        except OSError as e:
            print(f"\n  Error reading {printable(filepath)}: {printable(e)}")
            return "error"

        email_msg = BytesHeaderParser().parsebytes(raw_data)
        provider_id = self._local_provider_id(email_msg, raw_data)
        if not account:
            account = self._derive_account_from_from_header(email_msg)

        should_close = conn is None
        if conn is None:
            conn = connect_index(self.db.db_path)

        try:
            untracked_id = self._untracked_provider_id(conn, provider_id, account, raw_data)
            parsed = self._parse_for_index(raw_data, filepath, conn, attachments) if untracked_id else None
            if untracked_id and not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")  # No other command can register the same message or file from here
                untracked_id = self._untracked_provider_id(conn, provider_id, account, raw_data)
            if not untracked_id:
                return "duplicate"
            provider_id = untracked_id

            emails_dir = self.get_emails_dir("local")
            make_private_folder(emails_dir)
            dest_filepath, _ = self._save_email(raw_data, provider_id, emails_dir, conn)
            if not dest_filepath:
                return "error"

            metadata = sidecar.read_metadata(filepath)
            if metadata is not None:
                sidecar.write_metadata(dest_filepath, metadata)
            flush_path(dest_filepath.parent)  # Before the index says that the message is saved

            result = self._register_and_index(dest_filepath, raw_data, provider_id, account, conn, parsed=parsed)

            if result == "imported" and move:
                try:
                    # The source can be a file of the archive itself
                    if not is_same_file(filepath, dest_filepath) and not self._has_entry(filepath, conn):
                        filepath.unlink()
                except OSError:
                    pass

            return result
        except Exception as e:
            print(f"\n  Error importing {printable(filepath)}: {printable(e)}")
            return "error"
        finally:
            if should_close:
                with closing(conn):
                    conn.commit()

    def _confirmed_identity(self, filepath: Path, raw_data: bytes, metadata: dict | None) -> tuple[str, str] | None:
        """The ID and account that prepare-cleanup confirmed for a file, or None if cleanup would not accept them."""
        from ownmail.cleanup_verify import CleanupHold, verify_unindexed

        proof = metadata.get("confirmed") if metadata else None
        source = get_source_by_name(self.config, proof.get("source_name")) if isinstance(proof, dict) else None
        if source is None:
            return None
        filename = str(filepath.relative_to(self.archive_dir))
        try:
            owned = verify_unindexed(self.archive_dir, source, filename, hashlib.sha256(raw_data).hexdigest(), proof)
        except CleanupHold:
            return None
        return owned.saved_id, owned.account

    def register_scanned_email(
        self,
        filepath: Path,
        account: str | None = None,
        conn: sqlite3.Connection | None = None,
        attachments: AttachmentReader | None = None,
    ) -> str:
        """Register an .eml file already sitting in the archive dir, in place.

        No file is moved or copied - the file is indexed where it sits. A
        message whose sidecar has its server identity gets that ID and account,
        unless another message in the index already has them.

        Args:
            filepath: Path to the (already archived) .eml file
            account: Account to associate an email without a server identity
                with. Defaults to the address in the email's own From header.
            conn: Optional shared connection for batching
            attachments: Optional shared reader for batching

        Returns:
            "imported", "duplicate", or "error"
        """
        try:
            raw_data = read_file(filepath)
        except OSError as e:
            print(f"\n  Error reading {printable(filepath)}: {e.strerror}")
            return "error"

        from ownmail.live_sync import capture_provenance

        try:
            metadata = sidecar.load_metadata(filepath)
        except sidecar.UnreadableSidecar as error:
            print(f"\n  Cannot use the sidecar of {printable(filepath.name)}: {printable(error)}")
            metadata = None
        try:
            provenance = capture_provenance(self, filepath, raw_data, metadata)
        except (ValueError, TypeError, OSError) as error:
            print(f"\n  Incomplete capture: {printable(error)}")
            return "error"
        fallback_date = confirmed = None
        if provenance:
            provider_id, account, fallback_date = provenance
        else:
            email_msg = BytesHeaderParser().parsebytes(raw_data)
            provider_id = self._local_provider_id(email_msg, raw_data)
            if not account:
                account = self._derive_account_from_from_header(email_msg)
            confirmed = self._confirmed_identity(filepath, raw_data, metadata)

        should_close = conn is None
        if conn is None:
            conn = connect_index(self.db.db_path)

        def untracked_identity() -> tuple[str | None, str]:
            """The ID, or None if the archive has a copy, and its account."""
            if confirmed:
                row = conn.execute(
                    "SELECT content_hash FROM emails WHERE provider_id = ? AND account = ?", confirmed
                ).fetchone()
                if row is None:
                    return confirmed
                if row[0] == hashlib.sha256(raw_data).hexdigest():
                    return None, account
            return self._untracked_provider_id(conn, provider_id, account, raw_data), account

        try:
            untracked_id, untracked_account = untracked_identity()
            parsed = None
            if (untracked_id or provenance) and not self._has_entry(filepath, conn):
                parsed = self._parse_for_index(raw_data, filepath, conn, attachments)
            if not conn.in_transaction and untracked_id:
                conn.execute("BEGIN IMMEDIATE")  # Wait for a command that is still saving the file
                untracked_id, untracked_account = untracked_identity()
            if self._has_entry(filepath, conn):
                return "duplicate"
            if not provenance:
                if not untracked_id:
                    return "duplicate"
                provider_id, account = untracked_id, untracked_account
            return self._register_and_index(
                filepath, raw_data, provider_id, account, conn, fallback_date=fallback_date, parsed=parsed
            )
        except Exception as e:
            print(f"\n  Error registering {printable(filepath)}: {printable(e)}")
            return "error"
        finally:
            if should_close:
                with closing(conn):
                    conn.commit()

    @staticmethod
    def _empty_batch_result() -> dict:
        return {"imported_count": 0, "duplicate_count": 0, "error_count": 0, "interrupted": False}

    def _run_batch(
        self,
        files: list[Path],
        process_fn,
        noun: str,
        count_label: str,
        attachments: AttachmentReader | None = None,
    ) -> dict:
        """Shared progress/Ctrl-C/batch-commit loop for import_path and scan_archive.

        Args:
            files: Files to process, in order
            process_fn: Callable(filepath, conn) -> "imported" | "duplicate" | "error"
            noun: Operation name for the summary header (e.g. "Import", "Scan")
            count_label: Label for the success count line (e.g. "Imported", "Registered")
            attachments: The reader that process_fn uses, which Ctrl-C stops
        """
        result = self._empty_batch_result()
        print("(Press Ctrl-C to stop - progress is saved, you can resume anytime)\n")

        interrupted = False
        start_time = time.time()
        last_commit_count = 0
        COMMIT_INTERVAL = 10

        def signal_handler(signum, frame):
            nonlocal interrupted
            if interrupted:
                print("\n\nForce quit.")
                sys.exit(1)
            interrupted = True
            print("\n\n⏸ Stopping after current email... (Ctrl-C again to force quit)")
            if attachments:
                attachments.interrupt()

        with interruptible_batch(self.db.db_path, signal_handler) as conn:
            for i, filepath in enumerate(files, 1):
                if interrupted:
                    break

                print(f"\r\033[K  [{i}/{len(files)}] {printable(filepath.name[:40])}", end="", flush=True)

                try:
                    status = process_fn(filepath, conn)
                except KeyboardInterrupt:
                    break  # While reading attachments: not registered, so the next run takes it
                result[f"{status}_count"] += 1

                processed = result["imported_count"] + result["duplicate_count"] + result["error_count"]
                if processed - last_commit_count >= COMMIT_INTERVAL:
                    conn.commit()
                    last_commit_count = processed

        result["interrupted"] = interrupted
        elapsed = time.time() - start_time
        print("\n" + "-" * 50)
        print(f"{noun} {'Paused' if interrupted else 'Complete'}!")
        print(f"  {count_label}: {result['imported_count']} in {elapsed:.1f}s")
        if result["duplicate_count"]:
            print(f"  Skipped (duplicate): {result['duplicate_count']}")
        if result["error_count"]:
            print(f"  Errors: {result['error_count']}")
        if result["interrupted"]:
            print(f"\n  Run 'ownmail {noun.lower()}' again to resume.")
        print("-" * 50 + "\n")

        return result

    def import_path(
        self,
        path: Path,
        account: str | None = None,
        move: bool = False,
        dry_run: bool = False,
    ) -> dict:
        """Import .eml file(s) from an external path into the archive.

        Args:
            path: A single .eml file, or a directory to scan recursively
            account: Associate all imported emails with this account. If not
                given, each email's own From header address is used.
            move: Delete source files after a successful import (default: copy)
            dry_run: List what would be imported without doing it

        Returns:
            Dict with imported_count, duplicate_count, error_count, interrupted
        """
        if path.is_file():
            files = [path] if path.suffix.lower() == ".eml" else []
        else:
            files = sorted(path.rglob("*.eml"))

        if not files:
            print(f"No .eml files found under {path}")
            return self._empty_batch_result()

        print(f"Found {len(files)} .eml file(s)")
        if dry_run:
            for f in files:
                print(f"  would import: {printable(f)}")
            return self._empty_batch_result()

        with AttachmentReader() as attachments:
            return self._run_batch(
                files,
                lambda filepath, conn: self.import_email(
                    filepath, account=account, move=move, conn=conn, attachments=attachments
                ),
                noun="Import",
                count_label="Imported",
                attachments=attachments,
            )

    def unregistered_files(self, registered: set[str]) -> list[str]:
        """List the message files that none of the registered names leads to, even with other case or through a link."""
        similar = {}  # Name key -> paths
        folders = {}
        for filename in registered:
            key = name_key(full_name(self.archive_dir, filename, folders))
            similar.setdefault(key, []).append(self.archive_dir / filename)
        # The search does not enter linked folders, but the mail folders can be links
        folder_links = [self.archive_dir / name for name in ("emails", "sources")]
        roots = [self.archive_dir, *(folder for folder in folder_links if folder.is_symlink())]
        files = []
        for file in sorted(file for root in roots for file in root.rglob("*.[eE][mM][lL]")):
            filename = str(file.relative_to(self.archive_dir))
            if filename not in registered:
                key = name_key(full_name(self.archive_dir, filename, folders))
                if not _is_any_of(file, similar.get(key, ())):
                    files.append(filename)
                    similar.setdefault(key, []).append(file)  # Another link can lead to it again
        return files

    def scan_archive(
        self,
        account: str | None = None,
        dry_run: bool = False,
    ) -> dict:
        """Register .eml files present in the archive dir but untracked by the DB.

        Files are registered in place - nothing is moved or copied.

        Args:
            account: Associate all registered emails with this account. If
                not given, each email's own From header address is used.
            dry_run: List what would be registered without doing it

        Returns:
            Dict with imported_count, duplicate_count, error_count, interrupted
        """
        tracked = self.db.get_tracked_filenames() - {None}
        files = [self.archive_dir / filename for filename in self.unregistered_files(tracked)]

        if not files:
            print("No untracked .eml files found.")
            return self._empty_batch_result()

        print(f"Found {len(files)} untracked .eml file(s)")
        if dry_run:
            for f in files:
                print(f"  would register: {printable(f)}")
            return self._empty_batch_result()

        with AttachmentReader() as attachments:
            return self._run_batch(
                files,
                lambda filepath, conn: self.register_scanned_email(
                    filepath, account=account, conn=conn, attachments=attachments
                ),
                noun="Scan",
                count_label="Registered",
                attachments=attachments,
            )

    @staticmethod
    def _parse_email_datetime(email_msg) -> datetime | None:
        """Parse an email's date, in UTC, using the same robust logic as
        EmailParser (Korean weekday prefixes, numeric months, Received-header
        fallback, etc.).

        Returns:
            A UTC datetime, or None if the date couldn't be parsed.
        """
        date_str = str(email_msg.get("Date", ""))  # a Header when it holds raw 8-bit bytes
        if not date_str:
            date_str = EmailParser._extract_date_from_received(email_msg)
        date_str = EmailParser._normalize_date(date_str)
        try:
            return _parsedate_to_datetime(date_str).astimezone(timezone.utc)
        except Exception:
            return None

    def _save_email(
        self,
        raw_data: bytes,
        msg_id: str,
        emails_dir: Path,
        conn: sqlite3.Connection,
    ) -> tuple:
        """Save email to filesystem atomically, without replacing a file.

        If the name is taken, the new file gets a number, such as `_2`. The name
        of a missing file is taken as long as an entry has it. A file with the
        same contents but no entry is from an interrupted run and is used again.

        Returns:
            Tuple of (filepath, email_date_iso) or (None, None) on error
        """
        try:
            email_msg = BytesHeaderParser().parsebytes(raw_data)
            msg_date_utc = self._parse_email_datetime(email_msg)
            email_date_iso = None

            if msg_date_utc:
                date_prefix = msg_date_utc.strftime("%Y%m%d_%H%M%S")
                year_month = msg_date_utc.strftime("%Y/%m")
                email_date_iso = msg_date_utc.strftime("%Y-%m-%dT%H:%M:%S+00:00")
            else:
                date_prefix = "unknown"
                year_month = "unknown"

            msg_dir = emails_dir / year_month
            make_private_folder(msg_dir)

            # Create filename from date + hash of message ID
            safe_id = hashlib.sha256(msg_id.encode()).hexdigest()[:12]
            filepath = msg_dir / f"{date_prefix}_{safe_id}.eml"

            # Atomic write
            fd, temp_name = tempfile.mkstemp(dir=msg_dir, suffix=".tmp")
            temp_path = Path(temp_name)
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(raw_data)
                    flush_file(f)
                number = 1
                reused = False
                while self._has_entry(filepath, conn) or not (
                    (reused := self._has_contents(filepath, raw_data)) or rename_to_free_name(temp_path, filepath)
                ):
                    number += 1
                    filepath = msg_dir / f"{date_prefix}_{safe_id}_{number}.eml"
                if reused:  # An earlier version can have left the saved file without a flush
                    flush_path(filepath)
            finally:
                temp_path.unlink(missing_ok=True)

            return filepath, email_date_iso

        except Exception as e:
            print(f"\n  Error saving {printable(msg_id)}: {printable(e)}")
            return None, None

    def _has_entry(self, filepath: Path, conn: sqlite3.Connection) -> bool:
        """Tell whether an entry names a file, even if the path leads to the archive through a link."""
        resolved = filepath.parent.resolve() / filepath.name
        names = (os.path.relpath(filepath, self.archive_dir), os.path.relpath(resolved, self.archive_dir.resolve()))
        query = "SELECT 1 FROM emails WHERE filename IN (CAST(? AS TEXT), CAST(? AS TEXT))"
        # As bytes, because sqlite3 refuses text that is not UTF-8
        return conn.execute(query, [name.encode(errors="surrogateescape") for name in names]).fetchone() is not None

    @staticmethod
    def _has_contents(filepath: Path, raw_data: bytes) -> bool:
        try:
            return not filepath.is_symlink() and read_file(filepath) == raw_data
        except OSError:
            return False

    def _index_email(
        self,
        email_id: str,
        filepath: Path,
        content: bytes = None,
        skip_delete: bool = False,
        parsed: dict | None = None,
    ) -> bool:
        """Index an email for full-text search.

        Args:
            email_id: 24-char hex hash
            filepath: Path to .eml file
            content: Raw email bytes (avoids re-reading file)
            skip_delete: Skip DELETE before INSERT (for new emails)
            parsed: Result of _parse_for_index; None parses here, without attachment contents

        Returns:
            True if successful
        """
        try:
            # Parse email
            if parsed is None:
                parsed = EmailParser.parse_file(content=content or filepath.read_bytes())

            # Use batch connection if available
            conn = self._batch_conn

            self.db.index_email(
                email_id=email_id,
                subject=parsed["subject"],
                sender=parsed["sender"],
                recipients=parsed["recipients"],
                date_str=parsed["date_str"],
                body=parsed["body"],
                snippet=parsed["snippet"],
                attachments=parsed["attachments"],
                labels=sidecar.read_labels(filepath),
                conn=conn,
                skip_delete=skip_delete,
                thread_inputs=parsed["thread_inputs"],
            )

            return True

        except Exception as e:
            print(f"\n  Error indexing {printable(filepath)}: {printable(e)}")
            return False

    # -------------------------------------------------------------------------
    # Search
    # -------------------------------------------------------------------------

    def search(
        self,
        query: str,
        account: str = None,
        limit: int = 50,
        offset: int = 0,
        sort: str = "relevance",
        tz=None,
    ) -> list:
        """Search emails.

        Args:
            query: Search query
            account: Filter to specific account (optional)
            limit: Maximum results
            offset: Number of results to skip (for pagination)
            sort: Sort order - 'relevance', 'date_desc', or 'date_asc'
            tz: Time zone of before:/after: dates (None = the computer's local zone)

        Returns:
            List of search results
        """
        from ownmail.active_search import search

        return search(self, query, account=account, limit=limit, offset=offset, sort=sort, tz=tz)

    # -------------------------------------------------------------------------
    # Helpers
    # -------------------------------------------------------------------------

    @staticmethod
    def _format_size(size_bytes: int) -> str:
        """Format file size for display."""
        if size_bytes > 1_000_000:
            return f"{size_bytes / 1_000_000:.1f}MB"
        elif size_bytes > 1_000:
            return f"{size_bytes / 1_000:.0f}KB"
        else:
            return f"{size_bytes}B"

    @staticmethod
    def _format_eta(eta_seconds: float, iteration: int) -> str:
        """Format ETA for display."""
        if iteration < 3:
            return "..."
        elif eta_seconds > 3600:
            return f"{eta_seconds / 3600:.1f}h"
        elif eta_seconds > 60:
            return f"{eta_seconds / 60:.0f}m"
        else:
            return f"{eta_seconds:.0f}s"
