"""IMAP email provider using App Passwords or plain credentials.

This is the recommended provider for Gmail users who want simple setup.
It uses IMAP with App Passwords instead of the Gmail API + OAuth.

Also supports any standard IMAP server (Fastmail, company mail, self-hosted, etc.).
"""

import email
import functools
import imaplib
import json
import math
import re
import socket
import ssl
import time
from dataclasses import dataclass, replace
from email.parser import BytesHeaderParser
from pathlib import Path

from ownmail import capture, roles
from ownmail.live import LiveLookupError, MessageTooLarge
from ownmail.providers import gmail_imap_cleanup, imap_cleanup, live_imap
from ownmail.providers.base import ConnectionLost, EmailProvider, TrashResult
from ownmail.same_message import SENDER_HEADERS, sender_headers
from ownmail.terminal import printable
from ownmail.thread_protection import ThreadProtection

# Default IMAP settings
DEFAULT_PORT = 993  # IMAPS
FETCH_BATCH_SIZE = 500  # UIDs per FETCH command (headers)
FETCH_BODY_BATCH_SIZE = 25  # UIDs per FETCH command (full messages)
BATCH_BYTES = 32_000_000  # Contents held at once, unless one message alone has more
MAX_MESSAGE_MB = 200  # The max_message_mb of a source that does not set it
MAX_LABEL_LENGTH = 1000  # Characters of a folder name as IMAP sends it
FOLDER_BATCH_DELAY = 0.1  # Seconds between folder scans
CONNECTION_TIMEOUT = 60  # Seconds to connect and receive the greeting
READ_TIMEOUT = 300  # Seconds without any data; a search of a large folder sends nothing until it ends

# Gmail-specific IMAP settings
GMAIL_IMAP_HOST = "imap.gmail.com"

# How to ask All Mail which of its messages a transient role holds, answered in
# All-Mail UID space so no headers are fetched.
#
# Only the roles that can be IN All Mail are here. Gmail keeps trash and spam
# out of it, so a message leaving either is delivered back into All Mail with a
# fresh UID and arrives as an ordinary arrival — nothing to diff.
#
# Drafts uses the RFC 3501 \Draft flag rather than a Gmail search term. That
# sidesteps the open question of whether the operator is `is:draft` or
# `in:draft`, which matters because X-GM-RAW reads an unrecognized term as a
# user label name and would filter nothing, silently.
_ALL_MAIL_ROLE_SEARCH = {
    roles.INBOX: 'X-GM-RAW "in:inbox"',
    roles.DRAFTS: "DRAFT",
}


def _close_socket(conn: imaplib.IMAP4) -> None:
    try:
        conn.shutdown()
    except OSError:
        pass


# Where imaplib keeps warnings that are not under NO
_WARNINGS = ("BAD", "CORRUPTION")
# The name of an answer and of the code in it, also in the line that ends a command
_NAMES = re.compile(rb"(?i)(?:\*(?: [0-9]+)?|[A-Z]+[0-9]+) (?:(?:OK|NO|BAD|BYE|PREAUTH) \[)?[A-Z-]+")


def _request(name: str):
    method = getattr(imaplib.IMAP4_SSL, name)

    @functools.wraps(method)
    def request(self, *args, **kwargs):
        # Callers look for warnings under NO. imaplib keeps the other kinds until the next select.
        for kind in _WARNINGS:
            self.untagged_responses.pop(kind, None)
        try:
            result = method(self, *args, **kwargs)
            for kind in _WARNINGS:
                if kind in self.untagged_responses:
                    self.untagged_responses.setdefault("NO", []).extend(self.untagged_responses.pop(kind))
            return result
        except imaplib.IMAP4.readonly:
            # A kind of abort, but the connection still works. imaplib would refuse
            # every command until the next select.
            self.untagged_responses.pop("READ-ONLY", None)
            raise
        except (OSError, imaplib.IMAP4.abort) as e:
            # The answer to a timed-out command can still arrive. The next command would
            # take it as its own, and a message could be saved under the ID of another.
            _close_socket(self)
            # imaplib hides a timeout while sending behind an abort
            cause = e.__context__ if isinstance(e.__context__, TimeoutError) else e
            raise ConnectionLost(f"The connection to {self.host} ended: {e}") from cause

    return request


class Connection(imaplib.IMAP4_SSL):
    """An IMAP connection whose requests raise ConnectionLost when it ends."""

    capability = _request("capability")
    login = _request("login")
    list = _request("list")
    select = _request("select")
    status = _request("status")
    uid = _request("uid")

    def readline(self):
        # A server may write these names in small letters too, but imaplib then drops or misreads the line
        line = super().readline()
        names = _NAMES.match(line)
        return names[0].upper() + line[names.end() :] if names else line


def connect(host: str, port: int = DEFAULT_PORT) -> Connection:
    """Open an IMAP connection to a server that proves it is the named host."""
    # Without a context, imaplib accepts any certificate
    context = ssl.create_default_context()
    timeout = socket.getdefaulttimeout()  # Set by a process that must not wait long
    try:
        mail = Connection(host, port, ssl_context=context, timeout=timeout or CONNECTION_TIMEOUT)
    except ssl.SSLCertVerificationError as e:
        raise ConnectionLost(
            f"The certificate of {host} could not be verified, so no password was sent: {e.verify_message}"
        ) from e
    except (OSError, imaplib.IMAP4.error) as e:
        raise ConnectionLost(f"Could not connect to {host}: {e}") from e
    mail.sock.settimeout(timeout or READ_TIMEOUT)
    return mail


def disconnect(conn: imaplib.IMAP4) -> None:
    """Log out, and close the socket even if the server no longer answers."""
    try:
        conn.logout()
    except Exception:
        _close_socket(conn)


def parse_list_response(folder_data) -> list[tuple[str, str, str]]:
    """Parse an IMAP LIST response into (name, flags, delimiter) tuples.

    Non-selectable folders (e.g. the "[Gmail]" parent) are dropped — nothing
    can be fetched from them. NIL hierarchy delimiters become empty strings.

    Args:
        folder_data: Raw response lines from IMAP4.list()

    Returns:
        List of (folder_name, flags, delimiter)
    """
    folders = []
    for item in folder_data:
        if not isinstance(item, bytes):
            continue
        # Folder list response: (\\Flags) ("delimiter" / NIL) "folder_name"
        match = re.match(rb'\((?P<flags>.*?)\) (?:"(?P<delim>.*?)"|(?i:NIL)) (?P<name>.*)', item)
        if not match:
            continue
        flags = match.group("flags").decode()
        if {"\\noselect", "\\nonexistent"} & set(flags.lower().split()):
            continue
        folders.append(
            (
                match.group("name").decode().strip('"'),
                flags,
                (match.group("delim") or b"").decode(),
            )
        )
    return folders


def discover_role_folders(conn, wanted: frozenset[str]) -> list[str]:
    """List folder names on a live connection whose role is in ``wanted``.

    Used by setup to show a user the real names their server uses for the
    roles ownmail excludes by default. Best effort — this is informational,
    so a server that answers LIST oddly returns nothing rather than failing
    the setup that credentials just succeeded at.

    Args:
        conn: Authenticated imaplib connection
        wanted: Roles to look for

    Returns:
        Matching folder names, in the order the server listed them
    """
    try:
        status, folder_data = conn.list()
        if status != "OK":
            return []
        return [
            name
            for name, flags, delimiter in parse_list_response(folder_data)
            if roles.role_for_imap_folder(name, flags, delimiter) in wanted
        ]
    except Exception:
        return []


def _reported_size(data, index) -> int | None:
    """The RFC822.SIZE that comes with the literal at this index of a FETCH answer, if it is clear."""
    rest = data[index + 1] if index + 1 < len(data) else None
    # A server may send the size after the literal instead. A flag can have the same name.
    answer = data[index][0] + (rest if isinstance(rest, bytes) else b"")
    sizes = {int(size) for size in re.findall(rb"RFC822\.SIZE (\d+)", answer, re.IGNORECASE)}
    return sizes.pop() if len(sizes) == 1 else None


def _fetched_uid(answer: bytes) -> int | None:
    """The UID in a FETCH answer, if it has exactly one."""
    uids = re.findall(rb"(?<![^ (])UID (\d+)(?![^ )])", live_imap.without_flags(answer), re.IGNORECASE)
    return int(uids[0]) if len(uids) == 1 else None


def _literal_uid(data, index) -> int | None:
    """The UID that comes with the literal at this index of a FETCH answer."""
    rest = data[index + 1] if index + 1 < len(data) else None
    # A server may send the UID after the literal instead. Another line starts the answer for another message.
    own = isinstance(rest, bytes) and rest.startswith((b" ", b")"))
    return _fetched_uid(data[index][0] + (rest if own else b""))


@dataclass
class _ServerCopy:
    """What a scan knows about one copy of a message with a Message-ID."""

    folder: str
    uid: int
    message_id: str
    headers: tuple[tuple[str, str], ...]
    size: int | None
    body_size: int | None = None


class ImapProvider(EmailProvider):
    """IMAP email provider.

    Supports:
    - Any IMAP server with SSL/TLS
    - Gmail via App Passwords (recommended for easy setup)
    - Folder-based labels (IMAP folders → labels)
    - Deduplication by Message-ID across folders
    - Incremental sync via UID tracking
    """

    def __init__(
        self,
        account: str,
        keychain,
        host: str = GMAIL_IMAP_HOST,
        port: int = DEFAULT_PORT,
        exclude_folders: list[str] | None = None,
        source_name: str = "imap",
        exclude_roles: list[str] | None = None,
        active_exclude_folders: list[str] | None = None,
        allow_cleanup: bool = False,
        max_message_mb: int | None = None,
    ):
        """Initialize IMAP provider.

        Args:
            account: Email address (e.g., 'alice@gmail.com')
            keychain: KeychainStorage instance
            host: IMAP server hostname
            port: IMAP server port (default: 993 for SSL)
            exclude_folders: Names of folders to skip, as mail programs show
                them or as IMAP sends them, ON TOP OF the role exclusion
                rather than instead of it. The escape hatch for folders no
                role describes.
            source_name: Source name from config
            exclude_roles: Canonical roles this source keeps out of the
                archive, or None for the default. Trash and spam are added
                whatever this says.
            active_exclude_folders: Folders omitted from Active tracking while
                new eligible messages remain capture candidates.
            allow_cleanup: Whether trash_message may change the mailbox.
            max_message_mb: Do not read messages that are larger, or None for
                no limit.
        """
        self._account = account
        self._keychain = keychain
        self._host = host
        self._port = port
        self._exclude_folders = [str(name) for name in exclude_folders or []]  # 2024 is a number in YAML
        self._active_exclude_folders = active_exclude_folders or []
        self._exclude_roles = roles.resolve_exclude_roles(exclude_roles)
        self._source_name = source_name
        self._conn: Connection | None = None
        self._folder_roles: dict[str, str] = {}
        self._watermarks: dict[str, dict] = {}
        self.uid_validity: dict[str, str] = {}  # What EmailArchive.uid_validity returns; scans add folders
        self._current_validity: dict[str, str | None] = {}
        self._label_folders: list[str] = []
        self._download_folders: list[str] = []
        self._unconfirmed: list[str] = []  # Folders whose UIDs the last scan could not list or match with archived ids
        self._incomplete: list[str] = []  # Folders where it knows the UIDs, but can lack messages or their headers
        self._cursor: dict[str, dict] = {}  # Folder -> its position after the last finished sync
        self._relisted_folders: set[str] = set()  # Rebuilt folders that the last scan listed in full
        self._seen: dict[tuple, list[dict]] = {}
        self.message_copies: dict[str, list[str]] = {}  # Composite id -> ids of all copies, in the last scan
        self._scan_used_all_mail = False
        self._excluded_ids: frozenset[str] = frozenset()
        self._allow_cleanup = allow_cleanup
        self._max_message_mb = max_message_mb
        self._sizes: dict[str, int | None] = {}  # Message id -> its RFC822.SIZE, or None if the server did not tell it
        self._long_folders: set[str] = set()  # Reported, because their names are no labels
        cleanup = gmail_imap_cleanup.GmailImapCleanup if self._is_gmail() else imap_cleanup.ImapCleanup
        self._cleanup = cleanup(self)
        self.follows_moves = not self._is_gmail()  # In Gmail, a message stays in All Mail

    @property
    def name(self) -> str:
        return "imap"

    @property
    def source_name(self) -> str:
        return self._source_name

    @property
    def account(self) -> str:
        return self._account

    @property
    def download_batch_size(self) -> int:
        """Number of messages to download per batch."""
        return FETCH_BODY_BATCH_SIZE

    @property
    def live_batch_size(self) -> int:
        return FETCH_BODY_BATCH_SIZE

    def content_batches(self, message_ids, size):
        """Split messages into batches by count and RFC822.SIZE. One of unknown size is alone in its batch."""
        for start in range(0, len(message_ids), FETCH_BATCH_SIZE):
            window = message_ids[start : start + FETCH_BATCH_SIZE]
            self._ask_sizes(window)
            batch, total = [], 0
            for message_id in window:
                contents = self._sizes.get(message_id)
                contents = math.inf if contents is None else contents
                if batch and (len(batch) == size or total + contents > BATCH_BYTES):
                    yield batch
                    batch, total = [], 0
                batch.append(message_id)
                total += contents
            yield batch

    def _ask_sizes(self, message_ids) -> None:
        """Ask for the sizes that no scan saw, with one request for each folder."""
        groups: dict[tuple, dict[int, str]] = {}
        for message_id in message_ids:
            locator = None if message_id in self._sizes else live_imap.locate(message_id)
            if locator:
                self._sizes[message_id] = None
                folder, validity, uid = locator
                groups.setdefault((folder, validity or self._current_validity.get(folder)), {})[uid] = message_id
        for (folder, validity), ids in groups.items():
            try:
                if live_imap._select(self, folder) != validity and validity:
                    continue
                status, data = self._conn.uid("fetch", ",".join(map(str, ids)), "(UID RFC822.SIZE)")
            except (LiveLookupError, imaplib.IMAP4.error):
                continue  # The request for the contents reports what is wrong
            for answer in data if status == "OK" else ():
                if isinstance(answer, bytes):
                    size = re.search(rb"\bRFC822\.SIZE (\d+)", live_imap.without_flags(answer), re.IGNORECASE)
                    uid = _fetched_uid(answer)
                    if size and uid in ids:
                        self._sizes[ids[uid]] = int(size[1])

    def too_large(self, message_id: str) -> MessageTooLarge | None:
        """The error for a message whose reported size is over the limit."""
        size = self._sizes.get(message_id)
        if self._max_message_mb is None or size is None or size <= self._max_message_mb * 1_000_000:
            return None
        folder, _, uid = live_imap.locate(message_id)
        return MessageTooLarge(
            f"Message {uid} in {folder} has {size / 1_000_000:.1f} MB, "
            f"more than max_message_mb ({self._max_message_mb}) allows"
        )

    live_read_ahead = FETCH_BATCH_SIZE  # As many as one request for sizes takes

    def read_live_messages(self, message_ids):
        """Read current lifecycle state and bodies in bounded folder batches."""
        return live_imap.read_messages(self, message_ids)

    def read_saved_messages(self, provider_ids):
        """Read messages by the "folder:uid" and "folder:uid@uidvalidity" IDs of earlier versions."""
        return live_imap.read_saved_messages(self, provider_ids)

    incremental_live = True
    reads_labels = True

    def list_live_messages(self, *, on_progress=None, incremental=False, sync_state=None, is_owned=None):
        """Enumerate Active scope together with new capture candidates."""
        return live_imap.list_messages(
            self, on_progress=on_progress, incremental=incremental, sync_state=sync_state, is_owned=is_owned
        )

    def can_defer_live_message(self, message, sync_state):
        """The next pass explicitly checks unresolved identities from this snapshot."""
        return message.identity_token in capture.load(sync_state).excluded

    def live_entry_in_scope(self, entry):
        """Check saved scope without reading mail outside configured tracking."""
        return live_imap.entry_in_scope(self, entry)

    def read_live_message(self, message_id):
        """Read current roles and contents without changing server mail."""
        return live_imap.read_message(self, message_id)

    def check_inbox(self, position: dict | None) -> tuple[bool, dict]:
        """Report whether mail entered or left Inbox since a position, and the current position."""
        return live_imap.check_inbox(self, position)

    def verify_cleanup_account(self) -> None:
        """Check the server's cleanup support; the sign-in itself established the account."""
        self._cleanup.verify()

    @property
    def unread_folders(self):
        return self._cleanup.unread if self.follows_moves else frozenset()

    def is_absent(self, message_id):
        """Whether one listing of its folder shows that the message is gone."""
        return self._cleanup.is_absent(message_id)

    def has_left(self, message_id):
        """Whether the folder in the ID no longer has the message."""
        return self._cleanup.has_left(message_id)

    def find_copies(self, contents, message_ids=()):
        """Find where the server has messages with these contents now. The IDs tell where they were."""
        return self._cleanup.find_copies(contents, message_ids)

    def check_thread_protection(self, message_id: str) -> ThreadProtection:
        """Report the state of the Gmail conversation, or on other servers what Inbox and Drafts refer to."""
        result = ThreadProtection(self.source_name, self.account, message_id)
        try:
            self._cleanup.verify()
            return self._cleanup.check(result)
        except ConnectionLost:
            raise
        except LiveLookupError as error:
            return replace(result, reason=f"Unfinished mail could not be checked: {error}")
        except Exception:
            return replace(result, reason="Unfinished mail could not be checked")

    def trash_message(self, message_id: str, thread_id: str | None) -> TrashResult:
        """Move one freshly verified candidate to the server's Trash folder.

        The caller must finish account, ownership, message, and link checks
        immediately beforehand. An uncertain result requires fresh checks
        before a retry.
        """
        result = TrashResult(self.source_name, self.account, message_id, thread_id)
        if not self._allow_cleanup:
            return replace(result, status="denied", reason="Cleanup is not allowed for this source")
        try:
            self._cleanup.verify()
            message = self._cleanup.select_for_move(message_id)
            if message.thread_id != thread_id:
                raise LiveLookupError("The message belongs to another conversation now")
        except (LiveLookupError, imaplib.IMAP4.error) as error:
            return replace(result, status="held", reason=str(error))
        try:
            status, reason = self._cleanup.move(message)
        except imaplib.IMAP4.error:
            status, reason = "denied", "The IMAP server rejected a cleanup command; recheck before retrying"
        return replace(result, status=status, reason=reason)

    def authenticate(self) -> None:
        """Connect and authenticate with the IMAP server."""
        password = self._keychain.load_imap_password(self._account, self._host, self._port)
        if not password:
            raise RuntimeError(f"No password found for {self._account}. Run 'ownmail setup' first.")

        try:
            self._conn = connect(self._host, self._port)
            self._conn.login(self._account, password)
            self._keychain.tie_imap_password(self._account, password, self._host, self._port)
            print(f"✓ Connected to {self._host} as {self._account}", flush=True)
        except ConnectionLost:
            self.close()
            raise
        except imaplib.IMAP4.error as e:
            self.close()
            error_msg = str(e)
            if "AUTHENTICATIONFAILED" in error_msg or "Invalid credentials" in error_msg:
                raise RuntimeError(
                    f"Authentication failed for {self._account}.\n"
                    "  Check that your App Password is correct.\n"
                    "  Run 'ownmail setup' to update credentials."
                ) from e
            raise RuntimeError(f"IMAP connection failed: {e}") from e

    def _list_folders(self) -> list[str]:
        """List the folders to download from.

        Also records each folder's canonical role in ``_folder_roles``, which
        is where the SPECIAL-USE flags from the LIST response are captured —
        they're only available here — and ``_label_folders``, which is a
        wider set: see ``_is_label_source``.

        Returns:
            List of folder names (decoded)
        """
        status, folder_data = self._conn.list()
        if status != "OK":
            raise RuntimeError("Failed to list IMAP folders")

        folders = []
        self._folder_roles = {}
        self._status_folders = set()
        self._label_folders = []
        for folder_name, flags, delimiter in parse_list_response(folder_data):
            if set(flags.lower().split()) & roles.IMAP_STATUS_ATTRIBUTES:
                self._status_folders.add(folder_name)
            role = roles.role_for_imap_folder(folder_name, flags, delimiter)
            if role:
                self._folder_roles[folder_name] = role

            if self._is_label_source(role):
                self._label_folders.append(folder_name)

            if self._is_excluded(folder_name, role):
                continue

            folders.append(folder_name)

        return folders

    def _excluded_roles(self) -> frozenset[str]:
        """Roles this source excludes from download.

        The single place the filter is read on this provider, matching
        ``GmailProvider._excluded_roles``.
        """
        return self._exclude_roles

    def _is_excluded(self, folder_name: str, role: str | None) -> bool:
        """Whether a folder should be skipped as a DOWNLOAD source.

        The two halves are ADDITIVE. Role exclusion is what makes the filter
        work on servers that don't spell their folders the Gmail way;
        ``exclude_folders`` names the folders no role describes. Naming a
        folder used to replace role exclusion wholesale, which was the only
        way to opt into archiving trash — a configuration that no longer
        exists, because purge cannot converge against it.
        """
        return roles.lists_folder(self._exclude_folders, folder_name) or role in self._excluded_roles()

    def _is_label_source(self, role: str | None) -> bool:
        """Whether a folder may contribute its name as a label.

        Not downloading from a folder is not the same as disowning what it
        says about a message that lives elsewhere. A NAMED exclusion is a
        statement about where mail comes from; the folder still describes
        real organization, and dropping it silently loses a label on messages
        that are archived from somewhere else.

        A ROLE exclusion is the opposite. On plain IMAP a message is in one
        folder, so a copy in trash sharing a Message-ID with the filed copy is
        a separate message — adopting the folder would relabel real mail as
        trash, which is exactly the archive damage TASK-25 exists to clean up.
        The same holds for the roles the filter is about: a healthy archive
        carries no INBOX label, and it gets there by never reading one.
        """
        return role not in self._excluded_roles()

    def _get_folder_uids(self, folder: str) -> list[int]:
        """Get all UIDs in a folder, and record the watermark they imply.

        The watermark comes from this listing because mail that arrives after
        it was never listed: a later one would step over that mail for good. A
        folder that cannot be listed gets none, so the next run lists it all.

        Args:
            folder: IMAP folder name

        Returns:
            List of message UIDs
        """
        select_data = self._open_folder(folder)
        if select_data is None:
            return []
        uidvalidity = self._read_uidvalidity(folder, select_data)
        known_validity = self._known_validity(folder)
        if uidvalidity != known_validity:
            self._relisted_folders.add(folder)

        uids = self._list_uids(folder)
        if uids is None:
            return []
        if folder in self._incomplete:
            return uids

        self._watermarks[folder] = {"max_uid": max(uids, default=0), "uidvalidity": uidvalidity or known_validity}
        return uids

    def _open_folder(self, folder: str) -> list | None:
        """Select a folder for a scan, and return the answer to the SELECT.

        Returns None after reporting a folder that the server refuses to open.
        As in _search_uids, the caller must not store a new position for it.
        """
        try:
            status, select_data = self._conn.select(f'"{folder}"', readonly=True)
        except imaplib.IMAP4.error:  # The server answered BAD, not NO
            status = "BAD"
        if status == "OK":
            return select_data
        if folder not in self._unconfirmed:
            self._unconfirmed.append(folder)
            print(
                f"  Could not check {printable(folder)}: the server refused to open it. The next run checks it again."
            )
        return None

    def _search_uids(self, folder: str, criterion: str = "ALL") -> list[int] | None:
        """The UIDs that a search of the selected folder finds.

        Returns None after reporting a search that fails. The caller must not
        store a new position for that folder, or its mail is never listed.
        """
        try:
            return self._search(criterion)
        except imaplib.IMAP4.error:
            pass
        if folder not in self._unconfirmed:
            self._unconfirmed.append(folder)
        print(f"  Could not check {printable(folder)}: the server refused to search it. The next run checks it again.")
        return None

    def _search(self, criterion: str) -> list[int]:
        """The UIDs that a search of the selected folder finds, or an error if the server refuses it."""

        def search(part):
            status, data = self._conn.uid("search", None, part)
            if status != "OK":
                raise imaplib.IMAP4.error(f"SEARCH {part} failed")
            return [int(uid) for uid in data[0].split()] if data and data[0] else []

        return live_imap.search_in_parts(self._conn, criterion, search)

    def _list_uids(self, folder: str, first: int = 1) -> list[int] | None:
        """The UIDs in the selected folder from the first one on, or None after a failure as in _search_uids.

        If a search comes with a warning, it can lack messages. The count of the folder shows whether a list of
        all messages is complete. Without that proof, the caller must not store a new position for the folder.
        """
        list_all = first <= 1 or live_imap.range_is_long(self._conn, first)
        uids = self._search_uids(folder, "ALL" if list_all else f"UID {first}:*")
        if uids is not None and self._conn.untagged_responses.get("NO"):
            every = uids if list_all else self._search_uids(folder)
            if every is None:
                return None
            if live_imap.lists_all(self._conn, every):
                uids = []  # A message that is only in the range arrived since. Others before it can be missing
            elif folder not in self._incomplete:
                self._incomplete.append(folder)
                print(
                    f"  Could not check all of {printable(folder)}: the server gave a warning with the search. "
                    "The next run checks it again."
                )
            uids = sorted({*uids, *every})
        # A range up to * also finds the last message if that is older
        return uids and [uid for uid in uids if uid >= first]

    def _enumerate_excluded(self, all_mail: str) -> frozenset[str]:
        """Composite ids in All Mail that a transient excluded role holds now.

        Gmail-over-IMAP downloads everything from All Mail, so a message
        leaving the inbox does not move: it keeps its All Mail UID and merely
        loses a label. No watermark can see that, and the folder scan cannot
        either — INBOX is excluded, and its UIDs are in a different UID space
        anyway. So membership is asked for in All-Mail UID space and diffed
        across runs, the same shape the Gmail API path uses.

        A failed SEARCH raises rather than answering "nothing is excluded".
        The graceful degradation here would be capturing the entire inbox.

        Args:
            all_mail: The All Mail folder's name on this server

        Returns:
            Composite ids currently in a transient excluded role
        """
        wanted = self._excluded_roles() & roles.TRANSIENT_EXCLUDE_ROLES & _ALL_MAIL_ROLE_SEARCH.keys()
        if not wanted:
            return frozenset()

        select_data = self._open_folder(all_mail)
        if select_data is None:
            raise RuntimeError(f"Cannot select folder: {all_mail}")
        self._read_uidvalidity(all_mail, select_data)

        ids: set[str] = set()
        for role in sorted(wanted):
            criterion = _ALL_MAIL_ROLE_SEARCH[role]
            try:
                uids = self._search(criterion)
            except imaplib.IMAP4.error as error:
                raise RuntimeError(f"Cannot determine which messages are in {role}: {error}") from error
            ids.update(self._composite_id(all_mail, uid) for uid in uids)

        return frozenset(ids)

    def _still_listed(self, all_mail: str, ids: frozenset[str]) -> frozenset[str]:
        """The ids All Mail still holds.

        A message deleted from the inbox leaves All Mail as well. Asking for
        it fails on every run, and a failed run never stores the state that
        would forget it.

        A failed SEARCH raises: reading it as "all deleted" would drop
        messages that were only filed, and nothing would list them again. If
        the SEARCH comes with a warning, the next run asks again for each
        message that it can have missed.
        """
        select_data = self._open_folder(all_mail)
        if select_data is None:
            raise RuntimeError(f"Cannot select folder: {all_mail}")
        self._read_uidvalidity(all_mail, select_data)
        try:
            uids = self._search("ALL")
        except imaplib.IMAP4.error as error:
            raise RuntimeError(f"Cannot determine which messages are still in {all_mail}") from error
        complete = live_imap.lists_all(self._conn, uids)
        if not uids and not complete:
            raise RuntimeError(f"Cannot determine which messages are still in {all_mail}")
        found = ids & {self._composite_id(all_mail, uid) for uid in uids}
        if self._conn.untagged_responses.get("NO") and not complete:
            self._excluded_ids |= ids - found
        return found

    def _get_copies(self, folder: str, uids: list[int]) -> dict[int, _ServerCopy]:
        """Fetch what identifies each message of a batch of UIDs.

        A batch that the server refuses makes the folder uncertain. As in
        _search_uids, the caller must not store a new position for it. Its
        messages are still downloaded: a second copy is better than none.

        Args:
            folder: Current selected folder
            uids: List of UIDs to fetch

        Returns:
            Dict mapping UID -> copy, without the messages that have no Message-ID
        """
        result = {}
        fields = " ".join(("MESSAGE-ID", *SENDER_HEADERS)).upper()
        # Fetch in batches to avoid command-line length limits
        for i in range(0, len(uids), FETCH_BATCH_SIZE):
            batch = uids[i : i + FETCH_BATCH_SIZE]
            uid_set = ",".join(str(u) for u in batch)

            try:
                status, data = self._conn.uid("fetch", uid_set, f"(RFC822.SIZE BODY.PEEK[HEADER.FIELDS ({fields})])")
            except imaplib.IMAP4.error:  # The server answered BAD, not NO
                status = "BAD"
            if status != "OK":
                self._watermarks.pop(folder, None)
                if folder not in self._incomplete:
                    self._incomplete.append(folder)
                    print(
                        f"  Could not check {printable(folder)}: the server refused to send message headers. "
                        "The next run checks it again."
                    )
                continue

            for index, item in enumerate(data):
                if not isinstance(item, tuple):
                    continue
                # First element: b'SEQ (UID NNNN RFC822.SIZE nnn BODY[HEADER.FIELDS (...)] {xx}'.
                # Match the UID, not the leading sequence number — callers look
                # these up by UID, and on servers where the two differ (any
                # mailbox with deletions) a seq-keyed map silently misses every
                # message, which loses cross-folder dedup and labels.
                uid = _literal_uid(data, index)
                if uid is None or not item[1]:
                    continue
                size = _reported_size(data, index)
                if folder in self._download_folders:
                    self._sizes[self._composite_id(folder, uid)] = size
                msg_id = self._extract_message_id(item[1])
                if msg_id:
                    result[uid] = _ServerCopy(
                        folder,
                        uid,
                        msg_id,
                        sender_headers(BytesHeaderParser().parsebytes(item[1])),
                        size,
                    )

        return result

    def _body_size(self, copy: _ServerCopy) -> int | None:
        """The size of a message without its headers, or None if unknown."""
        if copy.body_size is None and copy.size is not None:
            select_data = self._open_folder(copy.folder)
            if select_data is None:
                return None
            self._read_uidvalidity(copy.folder, select_data)
            if copy.folder in self._unconfirmed:
                return None
            status, data = self._conn.uid("fetch", str(copy.uid), "(BODY.PEEK[HEADER])")
            if status != "OK":
                return None
            for item in data:
                if isinstance(item, tuple):
                    copy.body_size = copy.size - len(item[1])
                    break
        return copy.body_size

    def _is_same_message(self, copy: _ServerCopy, other: _ServerCopy) -> bool:
        """Whether two copies with equal sender headers also have equal contents.

        A server adds headers on delivery, so the Sent copy and the received
        copy of one message differ in size but not in the size of the body.
        An unknown size counts as different: a visible duplicate is better
        than a message that is never downloaded.
        """
        if copy.size is not None and copy.size == other.size:
            return True
        size = self._body_size(copy)
        return size is not None and size == self._body_size(other)

    def _add_candidate(
        self, seen: dict[tuple, list[dict]], ids: list[str], folder: str, uid: int, copy, downloadable: bool
    ) -> None:
        """Elect one download per message, and record the folders of its copies.

        A copy in a folder we don't download from contributes its label and
        nothing else. A message without a Message-ID has nothing to dedup on,
        so it stands alone. This can select another folder.

        A message in a rebuilt folder and its copies are all listed: equal
        headers and sizes do not prove equal contents, and archived mail must
        not stand in for new mail. The download compares their hashes.
        """
        composite_id = self._composite_id(folder, uid)
        entry = None
        if copy:
            entries = seen.setdefault((copy.message_id, copy.headers), [])
            entry = next((e for e in entries if self._is_same_message(copy, e["copy"])), None)
            if entry is None:
                entry = {"copy": copy, "elected": None, "folders": [], "ids": []}
                entries.append(entry)
            entry["folders"].append(folder)
            entry["ids"].append(composite_id)
        else:
            self.message_copies[composite_id] = [composite_id]
        if downloadable:
            if entry:
                elected = entry["elected"]
                if elected and self._relisted_folders.isdisjoint((folder, elected)):
                    return
                entry["elected"] = elected or folder
            ids.append(composite_id)

    def _certain(self, ids) -> list[str]:
        """The ids outside the folders whose UIDs the scan could not confirm."""
        return [composite_id for composite_id in ids if self.id_folder(composite_id) not in self._unconfirmed]

    def _drop_uncertain(self, ids: list[str]) -> list[str]:
        """Drop the ids that a scan could not confirm, and elect other copies of their messages.

        This waits for the end of the scan, because any SELECT can show that a folder is uncertain.
        """
        if not self._unconfirmed:
            return ids
        ids = self._certain(ids)
        self.message_copies = {i: self.message_copies[i] for i in self._certain(self.message_copies)}
        listed = set(ids)
        for entry in (entry for entries in self._seen.values() for entry in entries):
            entry["ids"] = self._certain(entry["ids"])
            if listed.isdisjoint(entry["ids"]):
                ids += [i for i in entry["ids"] if self.id_folder(i) in self._download_folders][:1]
        return ids

    def _store_folder_lookup(self, seen: dict[tuple, list[dict]]) -> int:
        """Keep the folders of each message for its labels, and count duplicates."""
        # Every composite id gets an entry, not just the elected primary. Only
        # primaries are ever downloaded, so the rest are inert here — but
        # `relabel` matches archived rows by the provider_id they were captured
        # under, which is whichever folder won the election on that earlier run.
        self._folder_lookup = {}  # composite_id -> all folders holding it
        duplicates = 0
        for entry in (entry for entries in seen.values() for entry in entries):
            duplicates += len(entry["folders"]) - 1
            for composite_id in entry["ids"]:
                self._folder_lookup[composite_id] = entry["folders"]
                self.message_copies[composite_id] = entry["ids"]
        return duplicates

    def _extract_message_id(self, header_bytes: bytes) -> str | None:
        """Extract Message-ID value from header bytes."""
        try:
            msg = email.message_from_bytes(header_bytes)
            return msg.get("Message-ID", "").strip()
        except Exception:
            return None

    def _is_gmail(self) -> bool:
        """Check if this is a Gmail IMAP connection."""
        return self._host == GMAIL_IMAP_HOST

    def _get_all_mail_folder(self, folders: list[str]) -> str | None:
        """Find the All Mail folder if it exists.

        Matched by SPECIAL-USE role rather than name, so it works in every
        Gmail locale rather than the handful that were hardcoded here.
        """
        for f in folders:
            if self._folder_roles.get(f) == roles.ALL:
                return f
        return None

    def get_all_message_ids(self, since: str | None = None, until: str | None = None) -> list[str]:
        """Scan all folders and return deduplicated message identifiers.

        For Gmail: uses [Gmail]/All Mail as sole download source (it contains
        every message). Other folders are scanned only for label mapping.

        For other IMAP servers: scans all folders with Message-ID deduplication.

        Returns:
            List of composite ids (one per unique message)
        """
        folders = self._list_folders()
        print(f"  Found {len(folders)} folders to scan", flush=True)

        all_mail = self._get_all_mail_folder(folders) if self._is_gmail() else None
        self._scan_used_all_mail = bool(all_mail)
        self._watermarks = {}
        self._start_scan([all_mail] if all_mail else folders)
        if all_mail:
            return self._scan_gmail(folders, all_mail, since, until)
        else:
            return self._scan_standard(folders, since, until)

    def scan_folder_membership(self) -> dict[str, list[str]] | None:
        """Full scan returning composite_id -> every folder holding that message.

        This is the map the dedup scan already builds to label messages as they
        download, and which is otherwise discarded once the run ends. ``relabel``
        uses it to repair the labels on messages already in the archive, so no
        bodies are fetched.

        Returns:
            Composite id -> every folder name holding that message. None for
            the Gmail All-Mail path, which keys membership by Message-ID rather
            than by the composite id archived rows carry.
        """
        self.get_all_message_ids()
        if self._scan_used_all_mail:
            return None
        return {composite_id: self._short_enough(folders) for composite_id, folders in self._folder_lookup.items()}

    def _scan_gmail(
        self,
        folders: list[str],
        all_mail: str,
        since: str | None,
        until: str | None,
    ) -> list[str]:
        """Gmail-optimized scan: use [Gmail]/All Mail as sole download source.

        [Gmail]/All Mail contains every message, so no dedup is needed.
        Other folders are scanned for label mapping only (Message-ID headers
        fetched from smaller folders, not from All Mail).
        """
        # Phase 0: which of All Mail's messages are excluded right now. Read
        # before the listing, and kept for get_current_sync_state to store —
        # re-reading it afterwards would drop a message that left the inbox
        # mid-scan from both the listing and the stored membership, so the
        # next run's diff would never see it.
        self._excluded_ids = self._enumerate_excluded(all_mail)

        # Phase 1: Get all UIDs from All Mail (just SEARCH, no header fetch)
        print(f"  Scanning: {printable(all_mail)}...\033[K", end="\r", flush=True)
        all_mail_uids = self._get_folder_uids(all_mail)
        if all_mail_uids and (since or until):
            all_mail_uids = self._filter_uids_by_date(all_mail, all_mail_uids, since, until)

        all_ids = [self._composite_id(all_mail, uid) for uid in all_mail_uids]
        self.message_copies = {composite_id: [composite_id] for composite_id in (*all_ids, *self._excluded_ids)}
        all_ids = [composite_id for composite_id in all_ids if composite_id not in self._excluded_ids]
        all_ids = self._drop_uncertain(all_ids)

        # Phase 2: Scan other folders for label mapping
        # Build message_id -> [folders] from smaller folders. Drawn from the
        # label sources rather than the download sources, so a folder excluded
        # by name still labels the copy in All Mail.
        message_id_to_folders: dict[str, list[str]] = {}
        other_folders = [f for f in self._label_folders if f != all_mail]
        total_label_msgs = 0

        for folder in other_folders:
            print(f"  Scanning labels: {printable(folder)}...\033[K", end="\r", flush=True)
            uids = self._get_folder_uids(folder)
            if not uids:
                continue
            if since or until:
                uids = self._filter_uids_by_date(folder, uids, since, until)
                if not uids:
                    continue

            for copy in self._get_copies(folder, uids).values():
                message_id_to_folders.setdefault(copy.message_id, []).append(folder)
            total_label_msgs += len(uids)
            time.sleep(FOLDER_BATCH_DELAY)

        # Store for label enrichment during download
        self._message_id_to_folders = message_id_to_folders
        self._folder_lookup = {}

        if self._excluded_ids:
            print(f"  {len(self._excluded_ids)} message(s) not yet eligible (inbox/drafts)")
        print(f"  Found {len(all_ids)} messages ({total_label_msgs} label entries from {len(other_folders)} folders)")
        return all_ids

    def _scan_standard(
        self,
        folders: list[str],
        since: str | None,
        until: str | None,
    ) -> list[str]:
        """Standard IMAP scan with Message-ID deduplication across folders."""

        # Phase 1: Scan every label source for UIDs and Message-IDs. That is a
        # superset of the download sources, so a message is elected for
        # download only from a folder it may be downloaded from — a copy
        # sitting solely in an excluded folder contributes its label and
        # nothing else.
        seen = self._seen
        all_ids = []
        downloadable = set(folders)
        # Nothing to diff on this path: a message leaving an excluded folder
        # is delivered to its destination, which allocates a UID above that
        # folder's watermark, so the departure arrives as an arrival.
        self._excluded_ids = frozenset()

        for folder in self._label_folders:
            print(f"  Scanning: {printable(folder)}...\033[K", end="\r", flush=True)

            uids = self._get_folder_uids(folder)
            if not uids:
                continue

            # If date filter is specified, narrow UIDs
            if since or until:
                uids = self._filter_uids_by_date(folder, uids, since, until)
                if not uids:
                    continue

            copies = self._get_copies(folder, uids)
            for uid in uids:
                self._add_candidate(seen, all_ids, folder, uid, copies.get(uid), folder in downloadable)

            time.sleep(FOLDER_BATCH_DELAY)

        self._message_id_to_folders = {}
        all_ids = self._drop_uncertain(all_ids)
        total_dupes = self._store_folder_lookup(seen)
        print(f"  Found {len(all_ids)} unique messages ({total_dupes} duplicates across folders)")
        return all_ids

    def _filter_uids_by_date(
        self,
        folder: str,
        uids: list[int],
        since: str | None,
        until: str | None,
    ) -> list[int]:
        """Filter UIDs by date using IMAP SEARCH.

        Args:
            folder: Already selected folder
            uids: UIDs to filter
            since: Start date (YYYY-MM-DD)
            until: End date (YYYY-MM-DD)

        Returns:
            Filtered list of UIDs
        """
        # Re-select folder (may have changed)
        select_data = self._open_folder(folder)
        if select_data is None:
            return []
        self._read_uidvalidity(folder, select_data)

        criteria = []
        if since:
            # IMAP date format: DD-Mon-YYYY
            criteria.append(f"SINCE {self._to_imap_date(since)}")
        if until:
            criteria.append(f"BEFORE {self._to_imap_date(until)}")

        if not criteria:
            return uids

        date_uids = set(self._search_uids(folder, " ".join(criteria)) or ())
        return [uid for uid in uids if uid in date_uids]

    @staticmethod
    def _to_imap_date(date_str: str) -> str:
        """Convert YYYY-MM-DD to IMAP date format DD-Mon-YYYY."""
        from datetime import datetime

        dt = datetime.strptime(date_str, "%Y-%m-%d")
        return dt.strftime("%d-%b-%Y")

    def get_new_message_ids(
        self,
        since_state: str | None,
        since: str | None = None,
        until: str | None = None,
    ) -> tuple[list[str], str | None]:
        """Get download candidates since the last sync.

        Uses UID-based incremental sync: the cursor is a JSON dict mapping
        folder names to {"max_uid": N, "uidvalidity": V}.

        Plain IMAP needs no membership diff to be eligibility-driven, unlike
        the Gmail API. A message that leaves an excluded folder is *delivered*
        to its destination, which allocates a UID above that folder's
        watermark, so the transition arrives as an arrival. Restoring from
        trash on Gmail-over-IMAP works out the same way: All Mail holds
        neither trash nor spam, so the message reappears there with a fresh
        UID.

        What that argument does not cover is a message that stays put and
        merely loses a label — which is exactly what filing an inbox message
        does on Gmail-over-IMAP, where All Mail is the sole download source.
        That path alone carries a membership diff; see ``_enumerate_excluded``.

        Args:
            since_state: Capture state from the previous sync
            since: Date filter (YYYY-MM-DD)
            until: Date filter (YYYY-MM-DD)

        Returns:
            Tuple of (candidate_ids, new_state). Do not store the state if
            unchecked_folders names any folder: it steps over their mail.
        """
        prior = capture.load(since_state)
        try:
            state = json.loads(prior.cursor or "{}")
        except (json.JSONDecodeError, TypeError):
            state = None
        self._cursor = state or {}

        # Date filtering always does a full scan
        if since or until:
            return self.get_all_message_ids(since=since, until=until), None

        fingerprint = self._filter_fingerprint()

        # A full scan returns no state: the watermarks it implies are only
        # correct once every message has actually been downloaded, so
        # get_current_sync_state writes them at the end of the run.
        if not prior.cursor:
            return self.get_all_message_ids(), None

        if prior.stale(fingerprint):
            # Messages the old filter skipped sit below the watermark, so a
            # widened filter would otherwise capture nothing retroactively.
            print("  Download filter changed since last sync, rescanning...")
            return self.get_all_message_ids(), None

        if state is None:
            print("  Invalid sync state, performing full sync...")
            return self.get_all_message_ids(), None

        folders = self._list_folders()
        downloadable = set(folders)
        new_ids = []
        new_state = {}

        # Gmail optimization: only check [Gmail]/All Mail for new messages
        all_mail = self._get_all_mail_folder(folders) if self._is_gmail() else None
        self._start_scan([all_mail] if all_mail else folders)

        # Read membership before listing arrivals, and store this same
        # snapshot: a message filed mid-run is then seen as departed on the
        # next run rather than falling through both. Empty on every path but
        # Gmail-over-IMAP, which is the only one where filing a message does
        # not move it.
        self._excluded_ids = self._enumerate_excluded(all_mail) if all_mail else frozenset()
        # A rebuilt All Mail throws away the UID space the stored membership
        # is written in, leaving nothing to diff against.
        all_mail_rebuilt = False

        # For dedup across folders (standard path only)
        seen = self._seen
        # For Gmail label mapping
        message_id_to_folders: dict[str, list[str]] = {}

        for folder in self._label_folders:
            print(f"  Checking: {printable(folder)}...\033[K", end="\r", flush=True)

            select_data = self._open_folder(folder)
            if select_data is None:
                if folder in state:
                    new_state[folder] = state[folder]
                continue

            # Check UIDVALIDITY
            uidvalidity = self._read_uidvalidity(folder, select_data)
            folder_state = state.get(folder, {})
            old_validity = self._known_validity(folder)
            old_max_uid = folder_state.get("max_uid", 0)

            if old_validity and uidvalidity != old_validity:
                # UIDVALIDITY changed — folder was rebuilt, full rescan needed
                if uidvalidity:
                    print(f"  UIDVALIDITY changed for {printable(folder)}, rescanning...")
                old_max_uid = 0
                self._relisted_folders.add(folder)
                all_mail_rebuilt = all_mail_rebuilt or folder == all_mail

            # Search for UIDs > old_max_uid
            all_uids = self._list_uids(folder, old_max_uid + 1)
            if all_uids is None:
                if folder_state:
                    new_state[folder] = folder_state
                continue

            if all_uids:
                if all_mail and folder == all_mail:
                    # Gmail: All Mail UIDs are download candidates, no header fetch needed
                    for uid in all_uids:
                        composite_id = self._composite_id(all_mail, uid)
                        if composite_id not in self._excluded_ids:
                            new_ids.append(composite_id)
                elif all_mail:
                    # Gmail: other folders just contribute labels
                    for copy in self._get_copies(folder, all_uids).values():
                        message_id_to_folders.setdefault(copy.message_id, []).append(folder)
                else:
                    copies = self._get_copies(folder, all_uids)
                    for uid in all_uids:
                        self._add_candidate(seen, new_ids, folder, uid, copies.get(uid), folder in downloadable)
            if folder in self._incomplete:
                if folder_state:
                    new_state[folder] = folder_state
                continue

            # From the UIDs listed above, for the reason in _get_folder_uids
            new_state[folder] = {
                "max_uid": max(all_uids, default=old_max_uid),
                "uidvalidity": uidvalidity or old_validity,
            }

            time.sleep(FOLDER_BATCH_DELAY)

        new_ids = self._drop_uncertain(new_ids)
        # Store dedup/label info
        if all_mail:
            # Messages that merely lost their INBOX label since the last run.
            # They never moved, so no watermark saw them — the set difference
            # is the only evidence there is.
            if not all_mail_rebuilt:
                departed = prior.departed(self._excluded_ids) - set(new_ids)
                recovered = self._certain(sorted(self._still_listed(all_mail, departed))) if departed else []
                new_ids = self._certain(new_ids)  # That lookup can show that All Mail is uncertain
                if recovered:
                    print(f"  {len(recovered)} message(s) became eligible since last sync")
                    new_ids.extend(recovered)

            self._message_id_to_folders = message_id_to_folders
            self._folder_lookup = {}
        else:
            total_dupes = self._store_folder_lookup(seen)
            if total_dupes > 0:
                print(f"  ({total_dupes} duplicates across folders)")

        return new_ids, self._dump_state(new_state, fingerprint)

    def _filter_fingerprint(self) -> str:
        """A digest of what this source excludes from download.

        Both halves matter, and they are additive, so both go in: editing
        either the roles or the folder names is a filter change and has to
        invalidate the cursor.
        """
        return capture.fingerprint(*self._excluded_roles(), *self._exclude_folders)

    def _dump_state(self, cursor: dict, fingerprint: str) -> str:
        """Wrap a per-folder watermark map in the capture envelope.

        The excluded membership is empty except on Gmail-over-IMAP, where it
        is the only record of which All Mail messages the inbox still holds.
        Everywhere else IMAP detects departures through UID allocation, so
        there is nothing to diff. See ``get_new_message_ids``.
        """
        return capture.dump(
            capture.CaptureState(
                cursor=json.dumps(cursor),
                excluded=self._excluded_ids,
                fingerprint=fingerprint,
            )
        )

    def _get_uidvalidity(self, select_data) -> str | None:
        """Extract UIDVALIDITY from SELECT response."""
        # select_data is a list like [b'12345']
        # But UIDVALIDITY comes from the response code, not the data
        # We need to check the response from the last SELECT
        try:
            status, data = self._conn.response("UIDVALIDITY")
            if data and data[0]:
                return data[0].decode()
        except Exception:
            pass
        return None

    def _start_scan(self, download_folders: list[str]) -> None:
        """Forget what the last scan learned about IDs."""
        self._download_folders = download_folders
        self._current_validity = {}
        self._unconfirmed = []
        self._incomplete = []
        self._relisted_folders = set()
        self._seen = {}
        self._sizes = {}
        self.message_copies = {}

    def _read_uidvalidity(self, folder: str, select_data) -> str | None:
        """Note the UIDVALIDITY of the selected folder, for its composite ids.

        A folder that had one before and has none now can have been rebuilt, and
        one that changes during a scan was. Its UIDs then do not tell which
        messages are archived.
        """
        current = self._get_uidvalidity(select_data)
        changed = self._current_validity.setdefault(folder, current) != current
        if (changed or (not current and folder in self.uid_validity)) and folder not in self._unconfirmed:
            self._unconfirmed.append(folder)
            if folder in self._download_folders:
                print(
                    f"  Could not check {printable(folder)}: the server did not confirm its UIDVALIDITY, "
                    "so new mail there cannot be told from archived mail. The next run checks it again."
                )
        if current:
            self.uid_validity.setdefault(folder, current)
        return current

    @property
    def uncertain_folders(self) -> list[str]:
        """The folders that the last scan could not check in full, so their labels are not certain."""
        return list(dict.fromkeys(self._unconfirmed + self._incomplete))

    @property
    def unchecked_folders(self) -> list[str]:
        """The uncertain folders that mail is downloaded from."""
        return [folder for folder in self.uncertain_folders if folder in self._download_folders]

    def _known_validity(self, folder: str) -> str | None:
        """The UIDVALIDITY at the last finished sync, or the first known one if that stored none."""
        return self._cursor.get(folder, {}).get("uidvalidity") or self.uid_validity.get(folder)

    def _select_scanned(self, folder: str) -> bool:
        """Select a folder, and check that it still has the UIDs that the scan listed."""
        status, select_data = self._conn.select(f'"{folder}"', readonly=True)
        if status != "OK":
            return False
        current = self._get_uidvalidity(select_data)
        return self._current_validity.get(folder, current) == current

    def find_message(self, path: Path) -> list[str] | None:
        """The certain ids of an archived message's copies in the last full scan.

        Returns None if the scan saw no copy, or if the file cannot be read.
        """
        if not self._seen:  # An empty server, or Gmail, whose scan reads no headers
            return None
        try:
            raw = path.read_bytes()
        except OSError:
            return None
        end = re.search(rb"\n\r?\n", raw)
        head = raw[: end.end()] if end else raw
        headers = sender_headers(BytesHeaderParser().parsebytes(head))
        archived = _ServerCopy("", 0, self._extract_message_id(head) or "", headers, len(raw), len(raw) - len(head))
        for entry in self._seen.get((archived.message_id, headers), ()):
            if self._is_same_message(entry["copy"], archived):
                return entry["ids"]
        return None

    def _composite_id(self, folder: str, uid: int) -> str:
        """The id of a message: "folder:uid", or "folder:uid@uidvalidity" in a rebuilt folder.

        A rebuilt folder reuses UIDs, so there the short form can belong to
        another message that is already archived.
        """
        current = self._current_validity.get(folder)
        if not current or current == self.uid_validity[folder]:
            return f"{folder}:{uid}"
        return f"{folder}:{uid}@{current}"

    def is_outdated(self, composite_id: str) -> bool:
        """Whether the last scan found that the folder of this id was rebuilt since."""
        folder = self.id_folder(composite_id)
        if not self._current_validity.get(folder):
            return False
        return composite_id != self._composite_id(*self._parse_composite_id(composite_id))

    @staticmethod
    def id_folder(provider_id: str) -> str | None:
        """The folder of a composite id, or None for another kind of id."""
        locator = live_imap.saved_locator(provider_id)
        return locator[0] if locator else None

    @staticmethod
    def _parse_composite_id(composite_id: str) -> tuple[str, int]:
        """The folder and UID that a composite id names."""
        folder, uid = composite_id.rsplit(":", 1)
        return folder, int(uid.partition("@")[0])

    def _short_enough(self, labels) -> list[str]:
        """Leave out the names over MAX_LABEL_LENGTH, and report each once."""
        for name in {label for label in labels if len(label) > MAX_LABEL_LENGTH} - self._long_folders:
            self._long_folders.add(name)
            print(
                f"\n  Folder {printable(name[:60])}... is not saved as a label: "
                f"its name has more than {MAX_LABEL_LENGTH} characters"
            )
        return [label for label in labels if len(label) <= MAX_LABEL_LENGTH]

    def _archive_labels(self, labels):
        """Omit server status views while preserving ordinary folder names."""
        ignored = set(getattr(self, "_status_folders", ()))
        if self._is_gmail():
            ignored.update(roles.GMAIL_IMAP_STATUS_LABELS)
        return self._short_enough([label for label in labels if label not in ignored])

    def _get_labels_for_downloaded(self, composite_id: str, raw_data: bytes, folder: str) -> list[str]:
        """Determine labels for a downloaded message.

        For standard IMAP: uses _folder_lookup from dedup scan.
        For Gmail optimized path: extracts Message-ID from raw email
        and looks up which other folders contain it.
        """
        # Standard path: folder lookup populated during dedup scan
        folder_lookup = getattr(self, "_folder_lookup", {})
        if composite_id in folder_lookup:
            return self._archive_labels(folder_lookup[composite_id])

        # Gmail optimized path: look up Message-ID from raw email content
        msg_id_to_folders = getattr(self, "_message_id_to_folders", None)
        if msg_id_to_folders:
            try:
                msg = BytesHeaderParser().parsebytes(raw_data)
                message_id = msg.get("Message-ID", "").strip()
                if message_id and message_id in msg_id_to_folders:
                    return self._archive_labels([folder] + msg_id_to_folders[message_id])
            except Exception:
                pass

        return self._archive_labels([folder])

    def download_message(self, msg_id: str) -> tuple[bytes, list[str]]:
        """Download a message by its composite ID.

        Returns:
            Tuple of (raw_email_bytes, labels)
            Labels are the IMAP folder names where this message appears.
        """
        folder, uid = self._parse_composite_id(msg_id)

        if error := self.too_large(msg_id):
            raise error

        # readonly=True and BODY.PEEK[] both keep \Seen off: RFC 3501 says a
        # plain RFC822/BODY[] fetch sets \Seen as a side effect, which would
        # mark the user's entire mailbox read while archiving it. Don't drop
        # either one.
        if not self._select_scanned(folder):
            raise RuntimeError(f"Cannot select folder: {folder}, or its UIDs changed since the scan")

        # Fetch the full message. BODY.PEEK[] rather than RFC822 because iCloud
        # answers an RFC822 fetch with a bare '* 1 FETCH (UID 194)' — OK status,
        # no message data — and every download fails.
        status, data = self._conn.uid("fetch", str(uid), "(RFC822.SIZE BODY.PEEK[])")
        if status != "OK" or not data or data[0] is None:
            raise RuntimeError(f"Failed to fetch message {msg_id}")

        # data is [(b'seq (UID nnn RFC822.SIZE size BODY[] {size}', b'raw_email'), b')']
        raw_data = None
        for index, item in enumerate(data):
            if isinstance(item, tuple) and len(item) == 2:
                raw_data, size = item[1], _reported_size(data, index)
                break

        if raw_data is None:
            raise RuntimeError(f"No message data for {msg_id}")
        doubt = size != len(raw_data) or self._conn.untagged_responses.get("NO")
        if doubt and live_imap.is_cut_short(self._conn, uid, raw_data):
            raise RuntimeError(live_imap.CUT_SHORT)

        # Labels = all folders this message appears in
        labels = self._get_labels_for_downloaded(msg_id, raw_data, folder)

        return raw_data, labels

    def download_messages_batch(self, msg_ids: list[str]) -> dict[str, tuple[bytes | None, list[str], str | None]]:
        """Download multiple messages, grouped by folder for efficiency.

        Groups message IDs by folder to minimize SELECT calls, then uses
        batched FETCH commands to download multiple messages at once.

        Args:
            msg_ids: List of composite IDs

        Returns:
            Dict mapping msg_id -> (raw_data, labels, error_msg)

        Raises:
            ConnectionLost: The connection ended. Its results hold the answers of the requests before.
        """
        results: dict[str, tuple[bytes | None, list[str], str | None]] = {}

        # Group by folder to minimize SELECT calls
        folder_groups: dict[str, list[tuple[str, int]]] = {}
        for msg_id in msg_ids:
            folder, uid = self._parse_composite_id(msg_id)
            folder_groups.setdefault(folder, []).append((msg_id, uid))

        try:
            self._fetch_folder_groups(folder_groups, results)
        except ConnectionLost as e:
            e.results = results
            raise
        finally:
            # Resolve labels for successfully downloaded messages
            for mid, (raw_data, labels, _error) in list(results.items()):
                if raw_data is not None and labels is None:
                    folder, _ = self._parse_composite_id(mid)
                    results[mid] = (raw_data, self._get_labels_for_downloaded(mid, raw_data, folder), None)

        return results

    def _fetch_folder_groups(self, folder_groups, results) -> None:
        """Fetch the messages of each folder into results, with labels left as None."""
        for folder, items in folder_groups.items():
            too_large = {msg_id: error for msg_id, _ in items if (error := self.too_large(msg_id))}
            results.update({msg_id: (None, [], str(error)) for msg_id, error in too_large.items()})
            items = [item for item in items if item[0] not in too_large]
            # Select folder once for all messages in it. readonly=True is the
            # second half of the \Seen protection — see download_message.
            if not self._select_scanned(folder):
                for msg_id, _ in items:
                    results[msg_id] = (None, [], f"Cannot select folder: {folder}, or its UIDs changed since the scan")
                continue

            # Fetch full messages in batches
            for i in range(0, len(items), FETCH_BODY_BATCH_SIZE):
                batch = items[i : i + FETCH_BODY_BATCH_SIZE]
                uid_set = ",".join(str(uid) for _, uid in batch)
                uid_map = {uid: mid for mid, uid in batch}

                try:
                    status, data = self._conn.uid("fetch", uid_set, "(RFC822.SIZE BODY.PEEK[])")
                except ConnectionLost:
                    raise
                except Exception as e:
                    for mid, _ in batch:
                        results[mid] = (None, [], str(e))
                    continue

                if status != "OK":
                    for mid, _ in batch:
                        results[mid] = (None, [], f"FETCH failed in {folder}")
                    continue

                # Parse response — extract UID from inside parens.
                # IMAP response: b'SEQ (UID NNNN RFC822.SIZE size BODY[] {size}'. Keying on the
                # UID rather than position matters: iCloud returns the messages
                # of a batch in whatever order it likes.
                fetched_uids: set = set()
                warned = self._conn.untagged_responses.get("NO")
                unproven = {}  # Checked last, so that a lost connection does not cost the other messages
                for index, item in enumerate(data):
                    if isinstance(item, tuple) and len(item) == 2:
                        uid = _literal_uid(data, index)
                        if uid is not None:
                            mid = uid_map.get(uid)
                            if mid:
                                if _reported_size(data, index) == len(item[1]) and not warned:
                                    results[mid] = (item[1], None, None)  # labels resolved below
                                else:
                                    unproven[uid] = mid, item[1]
                                fetched_uids.add(uid)
                for uid, (mid, raw) in unproven.items():
                    if mid in results:
                        continue  # The server also sent a copy with the right size
                    cut_short = live_imap.is_cut_short(self._conn, uid, raw)
                    results[mid] = (None, [], live_imap.CUT_SHORT) if cut_short else (raw, None, None)

                # Mark any missing UIDs as errors
                for mid, uid in batch:
                    if uid not in fetched_uids:
                        results.setdefault(mid, (None, [], f"No data for UID {uid}"))

    def get_current_sync_state(self) -> str | None:
        """Get current sync state (per-folder max UID + UIDVALIDITY).

        Written at the end of a full scan, once every message it listed has
        been downloaded — which is what makes the watermarks it records safe
        to resume from. Watermarks every LABEL source, not just the download
        sources, so a folder that only contributes labels is also scanned
        incrementally rather than in full on every run.

        Both the watermarks and the excluded membership are the ones the scan
        read, not fresh ones: see ``_get_folder_uids`` and ``_scan_gmail`` for
        why re-reading them here would lose mail that arrived or was filed
        while the run was downloading.

        Returns:
            Capture state as a JSON string
        """
        return self._dump_state(self._watermarks, self._filter_fingerprint())

    def close(self) -> None:
        """Close the IMAP connection."""
        if self._conn:
            disconnect(self._conn)
            self._conn = None
