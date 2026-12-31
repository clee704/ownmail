"""Protect unfinished conversations and move single finished messages to Trash over IMAP."""

import imaplib
import re
import time

from ownmail import roles
from ownmail.live import LiveLookupError
from ownmail.providers import live_imap
from ownmail.threads import message_identifiers

FLAG_CHECK_SECONDS = 300  # Between searches of ordinary folders for messages flagged as drafts
_HEADERS = "(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID REFERENCES IN-REPLY-TO)])"


class ImapCleanup:
    """Cleanup requests over one connection, and what they already learned about the server."""

    def __init__(self, provider):
        self._provider = provider
        self._features = None
        self._identifiers = {}  # Folder -> (UIDVALIDITY, {uid: identifiers}) of its Active mail
        self._checked = {}  # Ordinary folder -> when its flags were last searched

    def verify(self):
        """Require a server that can move one message to a Trash folder without erasing another."""
        if self._features is not None:
            return
        provider = self._provider
        if provider._is_gmail():
            raise LiveLookupError("Cleanup of a Gmail account requires a source of type gmail_api")
        if provider._conn is None:
            raise LiveLookupError("The IMAP account is not connected")
        # The list from before the sign-in can be shorter
        status, data = provider._conn.capability()
        if status != "OK" or not data or not isinstance(data[-1], bytes):
            raise LiveLookupError("The IMAP server did not list its features")
        features = set(data[-1].decode("ascii", "replace").upper().split())
        if not features & {"MOVE", "UIDPLUS"}:
            raise LiveLookupError("The IMAP server cannot move a single message: it lists neither MOVE nor UIDPLUS")
        _trash_folder(live_imap._folders(provider))
        self._features = features

    def active_identifiers(self):
        """Return the identifiers in the headers of all Active mail.

        Inbox and Drafts are listed again on every call. A message keeps its
        contents as long as its UID, so only headers of new messages are read.
        """
        found = set()
        for folder, state in live_imap._folders(self._provider).items():
            if state.roles & {roles.TRASH, roles.SPAM}:
                continue
            if not _is_active(state):
                if time.monotonic() - self._checked.get(folder, float("-inf")) < FLAG_CHECK_SECONDS:
                    found.update(*self._identifiers[folder][1].values())
                    continue
            found.update(*self._read_folder(folder, state).values())
        return frozenset(found)

    def _read_folder(self, folder, state):
        provider = self._provider
        validity = live_imap._select(provider, folder)
        if _is_active(state):
            uids = live_imap._uids(provider)
        else:
            uids = self._flagged_uids(folder, validity, state)
        known_validity, known = self._identifiers.get(folder, (None, {}))
        if known_validity != validity:
            known = {}
        found = {uid: known[uid] for uid in uids if uid in known}
        found |= self._fetch_identifiers([uid for uid in uids if uid not in known])
        self._identifiers[folder] = (validity, found)
        if not _is_active(state):
            self._checked[folder] = time.monotonic()
        return found

    def _flagged_uids(self, folder, validity, state):
        """Messages in an ordinary folder that their flags keep unfinished."""
        provider = self._provider
        uids = live_imap._active_uids(provider, folder, state)
        if uids is not None:
            return uids
        uids = []
        for message in live_imap._folder_messages(provider, folder, state):
            if isinstance(message, Exception):
                raise message
            if message.state not in {"eligible", "discarded"}:
                uids.append(live_imap._locator(message.message_id)[2])
        if live_imap._select(provider, folder) != validity:
            raise LiveLookupError("IMAP UIDVALIDITY changed during state checks")
        return uids

    def _fetch_identifiers(self, uids):
        from ownmail.providers.imap import FETCH_BATCH_SIZE

        found = {}
        for offset in range(0, len(uids), FETCH_BATCH_SIZE):
            batch = uids[offset : offset + FETCH_BATCH_SIZE]
            status, data = self._provider._conn.uid("fetch", ",".join(map(str, batch)), _HEADERS)
            if status != "OK" or not isinstance(data, list):
                raise LiveLookupError("IMAP fetch failed")
            for index, item in enumerate(data):
                if not isinstance(item, tuple):
                    continue
                # A server may send the UID after the headers instead
                rest = data[index + 1] if index + 1 < len(data) and isinstance(data[index + 1], bytes) else b""
                uid = re.search(rb"\bUID ([1-9][0-9]*)\b", item[0]) or re.search(rb"\bUID ([1-9][0-9]*)\b", rest)
                size = re.search(rb"\{([0-9]+)\}$", item[0])
                if uid is None or size is None or int(size[1]) != len(item[1]):
                    raise LiveLookupError("IMAP message headers are incomplete")
                found[int(uid[1])] = message_identifiers(item[1])
            if found.keys() ^ set(uids[: offset + len(batch)]):
                raise LiveLookupError("IMAP message headers are incomplete")
        return found

    def select_for_move(self, message_id):
        """Open the folder for changes and check the identity and flags once more in that session."""
        provider = self._provider
        folder, validity, uid = live_imap._locator(message_id)
        _trash_folder(provider._live_folders)
        try:
            if live_imap._select(provider, folder, readonly=False) != validity:
                raise LiveLookupError("IMAP UIDVALIDITY changed; prior identity is unverified")
        except imaplib.IMAP4.readonly as error:
            raise LiveLookupError("The IMAP server does not allow changes in this folder") from error
        state = provider._live_folders[folder]
        current = live_imap._fetch_many(provider, folder, validity, [uid], state)[uid]
        if isinstance(current, Exception):
            raise current
        if current.state != "eligible":
            raise LiveLookupError("Server message is Active, discarded, or unconfirmed")

    def move(self, message_id):
        """Move the message that select_for_move checked; return None if that is confirmed, or else what is known."""
        provider = self._provider
        conn = provider._conn
        folder, validity, uid = live_imap._locator(message_id)
        trash = live_imap._quote(_trash_folder(provider._live_folders))
        if "MOVE" in self._features:
            if conn.uid("move", str(uid), trash)[0] != "OK":
                return "The IMAP server refused the move"
        else:
            if conn.uid("copy", str(uid), trash)[0] != "OK":
                return "The IMAP server refused the copy to Trash; the message stays in its folder"
            # Copying a message that has just disappeared also succeeds, but then no copy is reported
            copied = conn.response("COPYUID")[1][-1]
            proof = re.fullmatch(rb"[0-9]+ ([0-9]+) [0-9]+", copied) if isinstance(copied, bytes) else None
            if proof is None or int(proof[1]) != uid:
                return "The IMAP server did not confirm the copy in Trash; the message stays in its folder"
            if conn.uid("store", str(uid), "+FLAGS.SILENT", r"(\Deleted)")[0] != "OK":
                return "The message was copied to Trash, but the IMAP server did not remove the original"
            # Without a UID, EXPUNGE erases every message that has the Deleted flag
            conn.uid("expunge", str(uid))
        if live_imap._select(provider, folder) != validity or live_imap._uids(provider, f"UID {uid}"):
            return "The message can still be in its folder; recheck before retrying"
        return None


def is_view(provider, folder):
    """Whether a folder only shows messages of other folders, where a move would take them from."""
    return roles.ALL in provider._live_folders[folder].roles or folder in provider._status_folders


def _is_active(state):
    return state.unfinished or state.uncertain or bool(state.roles & {roles.INBOX, roles.DRAFTS})


def _trash_folder(folders):
    marked = [name for name, state in folders.items() if state.marked_trash]
    if len(marked) != 1:
        raise LiveLookupError(f"The IMAP server must mark one folder as Trash, but it marks {len(marked)}")
    return marked[0]
