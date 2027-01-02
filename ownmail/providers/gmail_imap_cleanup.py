"""Protect unfinished conversations and move single finished messages to Trash in Gmail over IMAP.

Gmail's folders are labels: one message can be in several, and All Mail has
every message outside Spam and Trash. So All Mail decides which messages belong
to a conversation, and only the copy there is moved.
"""

from dataclasses import replace

from ownmail import roles
from ownmail.live import LiveLookupError
from ownmail.providers import imap_cleanup, live_imap

# An account can limit how many messages a folder shows. These are the values of maxFolderSize in
# https://developers.google.com/workspace/gmail/api/reference/rest/v1/ImapSettings
FOLDER_SIZE_LIMITS = frozenset({1000, 2000, 5000, 10000})
# Scheduled and snoozed mail has no documented folder or label in IMAP
_UNFINISHED = 'X-GM-RAW "in:inbox OR in:drafts OR in:scheduled OR in:snoozed"'
_ACTIVE = "The conversation has a message that is in Inbox, a draft, scheduled or snoozed"
_UNCLEAR = "A message of the conversation is marked as deleted, or has an unknown label or flag"


class GmailImapCleanup(imap_cleanup.ImapCleanup):
    """Cleanup requests that use Gmail's message and conversation IDs."""

    def __init__(self, provider):
        super().__init__(provider)
        self._shown = None  # The size and next UID of All Mail when it was last opened
        self._moved = False  # Whether cleanup moved a message since then

    def verify(self):
        """Require Gmail's extensions and an All Mail folder that shows every message."""
        if self._features is not None:
            return
        features = live_imap.server_features(self._provider)
        missing = {"X-GM-EXT-1", "MOVE"} - features
        if missing:
            raise LiveLookupError(f"Gmail does not list the features that cleanup needs: {', '.join(sorted(missing))}")
        folders = live_imap._folders(self._provider)
        imap_cleanup.check_folders(folders)
        self._open(_all_mail(folders))
        self._features = features

    def check(self, result):
        """Complete a ThreadProtection with the state of every message in the Gmail conversation."""
        provider = self._provider
        folder, validity, uid = live_imap._locator(result.message_id)
        folders = live_imap._folders(provider)
        imap_cleanup.check_folders(folders)
        if folder != _all_mail(folders):
            return replace(result, reason="Only the copy in All Mail can be moved")
        if self._open(folder) != validity:
            raise LiveLookupError("IMAP UIDVALIDITY changed; prior identity is unverified")
        state = folders[folder]
        candidate = live_imap._fetch_many(provider, folder, validity, [uid], state)[uid]
        if isinstance(candidate, Exception):
            raise candidate
        result = replace(result, thread_id=candidate.thread_id, candidate_roles=candidate.roles)
        conversation = f"X-GM-THRID {int(candidate.thread_id, 16)}"
        members = self._search(conversation)
        if uid not in members:
            raise LiveLookupError("Gmail did not find the message in its own conversation")
        for member in live_imap._metadata_messages(provider, folder, validity, state, members):
            if isinstance(member, Exception):
                raise member
            if member.thread_id != candidate.thread_id:
                raise LiveLookupError("Gmail returned a message of another conversation")
            if member.state == "active":
                return replace(result, active=True, reason=_ACTIVE)
            if member.state != "eligible":
                return replace(result, reason=_UNCLEAR)
        if self._search(f"{conversation} {_UNFINISHED}"):
            return replace(result, active=True, reason=_ACTIVE)
        # These folders also find a member that All Mail does not show
        for name, other in folders.items():
            if imap_cleanup.is_active(other) and not other.roles & {roles.TRASH, roles.SPAM}:
                self._open_folder(name)
                if self._search(conversation):
                    return replace(result, active=True, reason=_ACTIVE)
        return replace(result, complete=True, reason=None)

    def select_for_move(self, message_id):
        """Open All Mail for changes, and return the message after one more check of its identity and labels."""
        if live_imap._locator(message_id)[0] != _all_mail(self._provider._live_folders):
            raise LiveLookupError("Only the copy in All Mail can be moved")
        return super().select_for_move(message_id)

    def move(self, message):
        """Move the message that select_for_move returned and return a TrashResult status and reason.

        It is never marked as deleted or expunged: an account setting decides
        what Gmail does then, and one choice deletes the message forever.
        """
        folder, _, uid = live_imap._locator(message.message_id)
        trash = imap_cleanup.check_folders(self._provider._live_folders)
        self._provider._conn.uid("move", str(uid), live_imap._quote(trash))
        # The folders show what happened, also when Gmail reported a failure
        identity = f"X-GM-MSGID {int(message.identity_token.removeprefix('gmail:'), 16)}"
        try:
            self._open_folder(trash)
            in_trash = self._search(identity)
            self._open_folder(folder)
            left = self._search(identity)
        except LiveLookupError:
            return "denied", "The result of the move could not be checked"
        if in_trash and not left:
            self._moved = True
            return "trashed", None
        if left == [uid] and not in_trash:
            return "uncertain", "Gmail did not move the message"
        return "denied", "All Mail and Trash do not show whether the message was moved"

    def _all_uids(self, criterion="ALL"):
        uids = super()._all_uids(criterion)
        if len(uids) in FOLDER_SIZE_LIMITS:  # Mail can have arrived since _open checked this
            raise LiveLookupError("The folder has exactly as many messages as one of Gmail's folder size limits")
        return uids

    def _open(self, all_mail):
        """Open All Mail and return its UIDVALIDITY, unless an account setting can hide messages."""
        validity = self._open_folder(all_mail)
        following = self._provider._conn.response("UIDNEXT")[1][-1]
        count = self._provider._conn.response("EXISTS")[1][-1]
        if not isinstance(count, bytes) or not count.isdigit():
            raise LiveLookupError("Gmail did not report the size of All Mail")
        size = int(count)
        # A run's own move can bring All Mail down to one of these sizes. With the same next UID, no mail arrived
        # since then that a limit could hide.
        own = following is not None and self._shown == (size + self._moved, following)
        if size in FOLDER_SIZE_LIMITS and not own:
            raise LiveLookupError(
                f"All Mail has exactly {size} messages, which is one of Gmail's folder size limits, so messages "
                "can be hidden. In Gmail, open Settings > Forwarding and POP/IMAP and turn off the folder size "
                "limit. If it is off, try again when All Mail has another size"
            )
        self._shown, self._moved = (size, following), False
        return validity

    def _search(self, criterion):
        return live_imap._uids(self._provider, criterion, complete=True)


def _all_mail(folders):
    found = [name for name, state in folders.items() if roles.ALL in state.roles]
    if len(found) != 1:
        raise LiveLookupError(
            "Gmail does not show one All Mail folder over IMAP, so messages of a conversation could be missed. "
            "In Gmail, open Settings > Labels and turn on Show in IMAP for All Mail"
        )
    return found[0]
