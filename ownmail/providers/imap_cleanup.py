"""Protect unfinished conversations and move single finished messages to Trash over IMAP."""

import hashlib
import imaplib
import re
import time
from dataclasses import replace
from email.parser import BytesHeaderParser

from ownmail import roles
from ownmail.live import LiveLookupError, LiveMessage
from ownmail.providers import live_imap
from ownmail.threads import message_identifiers

FLAG_CHECK_SECONDS = 300  # Between searches of ordinary folders for messages flagged as drafts
# Between listings of a folder for is_absent. They also keep the connection open if no message needs a request.
LISTING_SECONDS = 60
# A search returns all UIDs in one line, and imaplib loses the connection if it is longer than 1,000,000 bytes
SEARCH_BYTES = 990_000
_NOT_READ = "The message could not be read"
_LINK_HEADERS = "MESSAGE-ID REFERENCES IN-REPLY-TO"
_HEADERS = re.compile(rb"\bBODY\[HEADER\.FIELDS \(([^)]*)\)\] \{([0-9]+)\}$", re.IGNORECASE)
_NO_HEADERS = re.compile(rb'(.*\bBODY\[HEADER\.FIELDS \([^)]*\)\] )""(.*)', re.IGNORECASE | re.DOTALL)


def _has_alert(conn):
    """Whether the server sent an alert. imaplib keeps the code only if it is in capitals."""
    lines = conn.untagged_responses.get("OK", [])
    return "ALERT" in conn.untagged_responses or any(b"[ALERT]" in line.upper() for line in lines)


class ImapCleanup:
    """Cleanup requests over one connection, and what they already learned about the server."""

    def __init__(self, provider):
        self._provider = provider
        self._features = None
        self._identifiers = {}  # Folder -> (UIDVALIDITY, {uid: identifiers}) of its Active mail
        self._checked = {}  # Ordinary folder -> when its flags were last searched
        self._listed = {}  # Folder -> when is_absent last listed it, and its UIDVALIDITY, next UID and UIDs then
        self._uids = {}  # Folder -> its UIDVALIDITY, next UID and UIDs when has_left last listed it
        self._places = None  # What _traits returns -> IDs of the messages with it, and the folders not read
        self._places_state = {}, {}  # The folder list at that time, and the UIDVALIDITY and next UID of each folder
        self._followed = {}  # Folder -> the highest UIDVALIDITY and UID that find_copies was asked about
        self._digests = {}  # ID -> SHA-256 of the messages that find_copies read
        self.unread = set()  # Folders that has_left or find_copies could not list

    def verify(self):
        """Require a server that can move one message to a Trash folder without erasing another."""
        if self._features is not None:
            return
        features = live_imap.server_features(self._provider)
        if "X-GM-EXT-1" in features:
            raise LiveLookupError("This is a Gmail account; cleanup needs host: imap.gmail.com in its source")
        if "UIDPLUS" not in features:
            raise LiveLookupError("The IMAP server cannot confirm a move to Trash: it does not list UIDPLUS")
        check_folders(self._list_folders())
        self._features = features

    def check(self, result):
        """Complete a ThreadProtection with what Inbox and Drafts refer to."""
        identifiers = self.active_identifiers()
        if is_view(self._provider, live_imap._locator(result.message_id)[0]):
            return replace(result, reason="The folder shows messages of other folders")
        return replace(result, active_identifiers=identifiers, complete=True, reason=None)

    def active_identifiers(self):
        """Return the identifiers in the headers of all Active mail.

        Inbox and Drafts are listed again on every call. A message keeps its
        contents as long as its UID, so only headers of new messages are read.
        """
        found = set()
        folders = self._list_folders()
        check_folders(folders)
        for folder, state in folders.items():
            if state.roles & {roles.TRASH, roles.SPAM}:
                continue
            if not is_active(state):
                if time.monotonic() - self._checked.get(folder, float("-inf")) < FLAG_CHECK_SECONDS:
                    found.update(*self._identifiers[folder][1].values())
                    continue
            found.update(*self._read_folder(folder, state).values())
        return frozenset(found)

    def _list_folders(self):
        try:
            folders = live_imap._folders(self._provider)
        except imaplib.IMAP4.error as error:
            raise LiveLookupError("The IMAP server refused the folder list") from error
        if self._provider._conn.untagged_responses.get("NO"):
            raise LiveLookupError("The IMAP server gave a warning with the folder list, so a folder can be missing")
        return folders

    def _list_messages(self, folder):
        """Return the UIDVALIDITY of a folder and the UIDs of all its messages."""
        return self._open_folder(folder), self._all_uids()

    def _open_folder(self, folder, *, readonly=True):
        """Open a folder and return its UIDVALIDITY, unless the server gives a warning."""
        return live_imap._select(self._provider, folder, readonly=readonly, complete=True)

    def _all_uids(self, criterion="ALL"):
        """Return the UIDs of all messages in the open folder."""
        provider = self._provider
        uids = live_imap._all_uids(provider, criterion, complete=True)
        # Mail can arrive during the search, so use the latest count. It proves nothing if
        # mail was also erased, because the list can then have a UID that is gone.
        count = provider._conn.response("EXISTS")[1][-1]
        erased = provider._conn.response("EXPUNGE")[1] != [None]
        if erased or not isinstance(count, bytes) or not count.isdigit() or len(uids) < int(count):
            raise LiveLookupError("IMAP search is incomplete")
        return uids

    def _read_folder(self, folder, state):
        if is_active(state):
            validity, uids = self._list_messages(folder)
        else:
            validity = self._open_folder(folder)
            uids = self._flagged_uids(folder, validity, state)
        known_validity, known = self._identifiers.get(folder, (None, {}))
        if known_validity != validity:
            known = {}
        found = {uid: known[uid] for uid in uids if uid in known}
        found |= self._fetch_headers([uid for uid in uids if uid not in known])
        self._identifiers[folder] = (validity, found)
        if not is_active(state):
            self._checked[folder] = time.monotonic()
        return found

    def _flagged_uids(self, folder, validity, state):
        """Messages in an ordinary folder that their flags keep unfinished."""
        provider = self._provider
        uids = live_imap._active_uids(provider, folder, state, complete=True)
        if uids is not None:
            return uids
        uids = []
        listed, present = self._list_messages(folder)
        for message in live_imap._metadata_messages(provider, folder, listed, state, present):
            if isinstance(message, Exception):
                raise message
            if message.state not in {"eligible", "discarded"}:
                uids.append(live_imap._locator(message.message_id)[2])
        if {listed, self._open_folder(folder)} != {validity}:
            raise LiveLookupError("IMAP UIDVALIDITY changed during state checks")
        return uids

    def _fetch_headers(self, uids, names=_LINK_HEADERS, read=message_identifiers):
        """Return what read finds in these headers of each message."""
        from ownmail.providers.imap import FETCH_BATCH_SIZE

        found = {}
        fields = f"(UID BODY.PEEK[HEADER.FIELDS ({names})])"
        for offset in range(0, len(uids), FETCH_BATCH_SIZE):
            batch = uids[offset : offset + FETCH_BATCH_SIZE]
            status, data = self._provider._conn.uid("fetch", ",".join(map(str, batch)), fields)
            if status != "OK" or not isinstance(data, list) or self._provider._conn.untagged_responses.get("NO"):
                raise LiveLookupError("IMAP fetch failed")
            live_imap.require_same_uids(self._provider)
            for index, item in enumerate(data):
                # A server may send the UID after the headers instead
                rest = data[index + 1] if index + 1 < len(data) and isinstance(data[index + 1], bytes) else b""
                if re.match(rb"[0-9]+ \(", rest):
                    rest = b""  # It starts the answer for another message
                empty = isinstance(item, bytes) and _NO_HEADERS.fullmatch(item)
                if empty:
                    item, rest = (empty[1] + b"{0}", b""), empty[2]  # None of the headers, and no literal
                if not isinstance(item, tuple):
                    continue
                section = _HEADERS.search(item[0])
                if section is None or set(section[1].upper().replace(b'"', b"").split()) != set(names.encode().split()):
                    raise LiveLookupError("IMAP message headers are incomplete")
                uid = re.search(rb"\bUID ([1-9][0-9]*)\b", item[0]) or re.search(rb"\bUID ([1-9][0-9]*)\b", rest)
                if uid is None or int(section[2]) != len(item[1]):
                    raise LiveLookupError("IMAP message headers are incomplete")
                if int(uid[1]) in found:
                    raise LiveLookupError("IMAP fetch returned a duplicate identity")
                found[int(uid[1])] = read(item[1])
            if found.keys() ^ set(uids[: offset + len(batch)]):
                raise LiveLookupError("IMAP message headers are incomplete")
        return found

    def is_absent(self, message_id):
        """Whether the message is gone, as a recent listing of its folder shows. No if there is any doubt.

        An older listing is still right, because a message that left never returns with the same UID.
        """
        folder, validity, uid = live_imap._locator(message_id)
        if folder not in self._listed or time.monotonic() - self._listed[folder][0] > LISTING_SECONDS:
            self._listed[folder] = time.monotonic(), None, 0, ()
            try:
                self._list_again(folder)
            except (LiveLookupError, imaplib.IMAP4.error):
                pass  # Without a listing, each message is looked up alone
        _, current, following, uids = self._listed[folder]
        return current == validity and uid < following and uid not in uids

    def _list_again(self, folder):
        conn = self._provider._conn
        validity = live_imap._select(self._provider, folder)
        warned = "NO" in conn.untagged_responses or _has_alert(conn)
        count = conn.untagged_responses.get("EXISTS", [None])[-1]
        # Mail that arrives from now on gets this UID or a higher one
        following = conn.untagged_responses.get("UIDNEXT", [None])[-1]
        if warned or not all(isinstance(number, bytes) and number.isdigit() for number in (count, following)):
            return
        # If the next UID is 1, the folder never had a message
        if int(following) > 1 and int(count) * (len(following) + 1) <= SEARCH_BYTES:
            # Mail that arrives before the search could make the answer too long, so the range leaves it out
            uids = self._all_uids(f"UID 1:{int(following) - 1}")
            if not _has_alert(conn):
                self._listed[folder] = time.monotonic(), validity, int(following), set(uids)

    def has_left(self, message_id):
        """Whether the folder no longer has the message. No if it was rebuilt or, as unread tells, not read."""
        provider = self._provider
        folder, validity, uid = live_imap._locator(message_id)
        if folder not in provider._live_folders:
            return True
        current, following, uids = self._uids.get(folder, (validity, 0, ()))
        if current == validity and uid >= following:  # The message can have arrived after the last listing
            try:
                current, uids = self._list_messages(folder)
                self._uids[folder] = current, max(self._next_uid(), uid + 1), set(uids)
            except (LiveLookupError, imaplib.IMAP4.error):
                self._uids[folder] = None, 0, ()
                self.unread.add(folder)
            current, _, uids = self._uids[folder]
        return current == validity and uid not in uids

    def _next_uid(self):
        """What the server announced as the next UID of the open folder, or 0."""
        following = self._provider._conn.untagged_responses.get("UIDNEXT", [None])[-1]
        return int(following) if isinstance(following, bytes) and following.isdigit() else 0

    def _places_are_older(self, message_ids):
        """Whether a folder returned or changed, or one of these messages arrived, after the headers were listed."""
        folders, listed = self._places_state
        older = self._list_folders() != folders
        for folder, validity, uid in filter(None, map(live_imap.locate, message_ids)):
            if folder in listed:
                position = int(validity or listed[folder][0]), uid
                # A list that was made for a message with a higher UID is also new enough for this one
                older = older or position >= max(listed[folder], self._followed.get(folder, (0, 0)))
        return older

    def _list_places_for(self, message_ids):
        """List all folders, or keep the last list if it is newer than these messages."""
        if self._places is None or self._places_are_older(message_ids):
            self._places = self._list_places()
        listed = self._places_state[1]
        for folder, validity, uid in filter(None, map(live_imap.locate, message_ids)):
            if folder in listed:
                position = int(validity or listed[folder][0]), uid + 1
                self._followed[folder] = max(position, self._followed.get(folder, position))
        return self._places

    def find_copies(self, contents, message_ids=()):
        """Look for messages with exactly these contents in every folder except Trash, Junk and views.

        The IDs tell where the messages were. A list of headers from before they arrived there is not used.
        Return, for each of them, the messages and the names of the folders that could not be listed.
        An error takes the place of a message that has the same headers and could not be read.
        """
        places, unread = self._list_places_for(message_ids)
        digests = [hashlib.sha256(raw).digest() for raw in contents]
        candidates = [places.get(_traits(raw), []) for raw in contents]
        current = self._read_same(dict.fromkeys(sum(candidates, [])), dict(zip(digests, contents)))
        result = []
        for raw, digest, message_ids in zip(contents, digests, candidates):
            copies = []
            for each in message_ids:
                if self._digests.get(each, digest) == digest:
                    copy = current[each]
                    # Only a copy with a doubt is here with other contents. It can be this message, cut short.
                    other = isinstance(copy, LiveMessage) and copy.raw != raw
                    copies.append(LiveLookupError(_NOT_READ) if other else copy)
            result.append((copies, sorted(unread)))
        return result

    def _read_same(self, message_ids, contents):
        """Return the messages with these contents by digest, and an error for each that could not be read.

        Many messages can have the same headers or even the same contents, so keep no other contents.
        """
        wanted = [each for each in message_ids if self._digests.get(each) in {None, *contents}]
        found = {}
        for batch in self._provider.content_batches(wanted, self._provider.live_batch_size):
            for message_id, message in live_imap.read_messages(self._provider, batch).items():
                self._digests.pop(message_id, None)
                digest = hashlib.sha256(message.raw).digest() if isinstance(message, LiveMessage) else None
                if digest is None or (message.raw_doubt and digest not in contents):
                    # It can be cut short or, if it is gone since the listing, in another folder now.
                    # A new error, because the one from the batch keeps the contents that the batch read
                    found[message_id] = LiveLookupError(_NOT_READ)
                    continue
                if not message.raw_doubt:
                    self._digests[message_id] = digest
                if digest in contents:
                    found[message_id] = replace(message, raw=contents[digest])
        return found

    def _list_places(self):
        """List all messages once by headers that are equal if the contents are."""
        provider = self._provider
        for _ in range(2):  # All again if a folder fails, because a message can have moved to one listed before
            places, unread, listed = {}, set(), {}
            folders = self._list_folders()
            for folder, state in folders.items():
                # A folder with a name such as All Mail can also be an ordinary one
                if state.roles & {roles.TRASH, roles.SPAM} or state.marked_all or folder in provider._status_folders:
                    continue
                try:
                    validity, uids = self._list_messages(folder)
                    listed[folder] = int(validity), self._next_uid()
                    found = self._fetch_headers(uids, f"{_LINK_HEADERS} DATE", _traits)
                except (LiveLookupError, imaplib.IMAP4.error):
                    unread.add(folder)
                    continue
                for uid, traits in found.items():
                    places.setdefault(traits, []).append(live_imap._message_id(folder, validity, uid))
            if not unread:
                break
        self.unread |= unread
        self._places_state = folders, listed
        return places, unread

    def select_for_move(self, message_id):
        """Open the folder for changes, and return the message after one more check of its identity and flags."""
        provider = self._provider
        folder, validity, uid = live_imap._locator(message_id)
        check_folders(provider._live_folders)
        try:
            if self._open_folder(folder, readonly=False) != validity:
                raise LiveLookupError("IMAP UIDVALIDITY changed; prior identity is unverified")
        except imaplib.IMAP4.readonly as error:
            raise LiveLookupError("The IMAP server does not allow changes in this folder") from error
        state = provider._live_folders[folder]
        current = live_imap._fetch_many(provider, folder, validity, [uid], state, final=True)[uid]
        if isinstance(current, Exception):
            raise current
        live_imap.require_same_uids(provider)
        if current.state != "eligible":
            raise LiveLookupError("Server message is Active, discarded, or unconfirmed")
        return current

    def move(self, message):
        """Move the message that select_for_move returned and return a TrashResult status and reason."""
        provider = self._provider
        conn = provider._conn
        folder, validity, uid = live_imap._locator(message.message_id)
        trash = live_imap._quote(check_folders(provider._live_folders))
        conn.response("COPYUID")  # Discard what an earlier command left
        if "MOVE" in self._features:
            refused = conn.uid("move", str(uid), trash)[0] != "OK"
            # A move that fails halfway can still report a copy. The last check then decides.
            if not self._confirms(uid):
                if refused:
                    return "uncertain", "The IMAP server refused the move"
                return "uncertain", "The IMAP server did not confirm the move; recheck before retrying"
        else:
            if conn.uid("copy", str(uid), trash)[0] != "OK":
                return "uncertain", "The IMAP server refused the copy to Trash; the message stays in its folder"
            # A server that fails the same way for every message would fill Trash with copies,
            # so each failure after a copy is "denied", which stops the run.
            if not self._confirms(uid):
                return "denied", (
                    "The IMAP server did not confirm the copy in Trash. Trash can have a copy, "
                    "and ownmail did not remove the original"
                )
            if self._is_rebuilt():
                return "denied", (
                    "The message was copied to Trash. Then the IMAP server rebuilt the folder, "
                    "so ownmail did not remove the original"
                )
            if conn.uid("store", str(uid), "+FLAGS.SILENT", r"(\Deleted)")[0] != "OK":
                return "denied", "The message was copied to Trash, but the IMAP server did not remove the original"
            if self._is_rebuilt():
                return "denied", (
                    "The message was copied to Trash. Then the IMAP server rebuilt the folder while ownmail "
                    "marked the original as deleted, so check the folder for a message with this mark"
                )
            # Without a UID, EXPUNGE erases every message that has the Deleted flag
            if conn.uid("expunge", str(uid))[0] != "OK":
                return "denied", "The message was copied to Trash, but the original is only marked as deleted"
        if not self._is_gone(folder, validity, uid):
            return "denied", "The message was copied to Trash, but it can still be in its folder"
        return "trashed", None

    def _is_rebuilt(self):
        """Whether the UID can name another message now."""
        try:
            live_imap.require_same_uids(self._provider)
        except LiveLookupError:
            return True
        return False

    def _is_gone(self, folder, validity, uid):
        try:
            if self._open_folder(folder) != validity:
                return False
            return not live_imap._uids(self._provider, f"UID {uid}", complete=True)
        except LiveLookupError:
            return False

    def _confirms(self, uid):
        """Whether the server reports a moved or copied message; a request for a vanished one also succeeds."""
        copied = self._provider._conn.response("COPYUID")[1][-1]
        if not isinstance(copied, bytes):
            return False
        # A set of one UID can be written as a range. imaplib reads up to the last bracket in the line.
        proof = re.match(rb"[1-9][0-9]* ([1-9][0-9]*)(?::\1)? ([1-9][0-9]*)(?::\2)?(?:\]|$)", copied)
        return proof is not None and int(proof[1]) == uid


def _traits(raw):
    """Identify a message well enough to read few others. Some messages have no Message-ID, so use the date too."""
    dates = BytesHeaderParser().parsebytes(raw).get_all("Date", [])
    return message_identifiers(raw), tuple(" ".join(str(date).split()) for date in dates)


def is_view(provider, folder):
    """Whether a folder only shows messages of other folders, where a move would take them from."""
    return roles.ALL in provider._live_folders[folder].roles or folder in provider._status_folders


def is_active(state):
    return state.unfinished or state.uncertain or bool(state.roles & {roles.INBOX, roles.DRAFTS})


def check_folders(folders):
    """Return the name of the Trash folder if the server shows all folders that decide what can be moved."""
    known = {role for state in folders.values() for role in state.roles}
    for role, name in ((roles.INBOX, "Inbox"), (roles.DRAFTS, "Drafts")):
        if role not in known:
            raise LiveLookupError(f"The IMAP server shows no {name} folder, so unfinished mail could be missed")
    marked = [name for name, state in folders.items() if state.marked_trash]
    if len(marked) != 1:
        raise LiveLookupError(f"The IMAP server must mark one folder as Trash, but it marks {len(marked)}")
    return marked[0]
