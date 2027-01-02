"""Strict, read-only IMAP lifecycle observations with UIDVALIDITY identity.

Inbox, Drafts, the Draft flag, Scheduled (RFC 9979), and SubmitPending
(RFC 5550) keep mail Active. Gmail shows scheduled mail only through its
in:scheduled search, so what that finds stays Active too. Other keywords are
tags that people and mail programs set, and do not affect state. Other
successfully checked mail is eligible; unrecognized state is held. Optional
attributes cannot expose a provider's unadvertised state. Folder names such as
Outbox have ambiguous semantics.
"""

import base64
import imaplib
import json
import re
from dataclasses import dataclass, replace

from ownmail import capture, roles
from ownmail.live import IdentityLost, LiveLookupError, LiveMessage, LiveSnapshot, message_state
from ownmail.providers.base import ConnectionLost

CUT_SHORT = "The IMAP server sent only the first part of the message"
_WARNED = "The IMAP server gave a warning with a search, so the result can be incomplete"
_FOLDERS_WARNED = "The IMAP server gave a warning with the folder list, so a folder can be missing"
_WRONG_SIZE = "Server contents do not have the size that the server reports"
_STRING = r'"(?:[^"\\]|\\.)*"|[^\s()"]+'
_LIST = re.compile(r'^\(([^)]*)\) ("(?:[^"\\]|\\.)*"|NIL) (' + _STRING + r")$")
_GMAIL_ROLES = {
    "\\Inbox": roles.INBOX,
    "\\Draft": roles.DRAFTS,
    "\\Drafts": roles.DRAFTS,
    "\\Sent": roles.SENT,
    "\\Trash": roles.TRASH,
    "\\Spam": roles.SPAM,
    "\\All": roles.ALL,
}
# A server can report changed flags in any response, also those of messages that were not requested
_FLAG_UPDATE = re.compile(rb"[1-9][0-9]* \((?:UID ([1-9][0-9]*) )?FLAGS \([^()]*\)(?: UID ([1-9][0-9]*))?\)")
# A server can send the size apart from the contents, here after the flags were removed
_SIZE_APART = re.compile(
    rb"[1-9][0-9]* \( *(?:UID ([0-9]+))? *RFC822\.SIZE ([0-9]+) *(?:UID ([0-9]+))? *\)", re.IGNORECASE
)
_FLAGS = re.compile(rb"\bFLAGS \([^()]*\)", re.IGNORECASE)
# A search returns all UIDs in one line, and imaplib loses the connection on a line of more than 1,000,000 bytes.
# A UID has at most 10 digits.
SEARCH_MESSAGES = 90_000
_BYTE_AT = re.compile(rb'\bBODY\[\]<([0-9]+)> "(?:[^"\\]|\\.)"(?=[ )])', re.IGNORECASE)
_SCHEDULED = 'X-GM-RAW "in:scheduled"'
_GMAIL_NONSTATE = roles.GMAIL_IMAP_STATUS_LABELS
_STANDARD_FLAGS = {"\\seen", "\\answered", "\\flagged", "\\deleted", "\\draft", "\\recent"}
# \Archive marks a filing place, not a state; see roles.ROLES.
_NONSTATE_ATTRIBUTES = {
    "\\archive",
    "\\flagged",
    "\\haschildren",
    "\\hasnochildren",
    "\\important",
    "\\marked",
    "\\noinferiors",
    "\\nonexistent",
    "\\remote",
    "\\subscribed",
    "\\unmarked",
}


def _has_unknown_flag(flags) -> bool:
    """Report a system flag with no known meaning; keywords have no backslash."""
    return any("\\" in flag and flag not in _STANDARD_FLAGS for flag in flags)


@dataclass(frozen=True)
class _FolderState:
    roles: frozenset[str]
    unfinished: bool = False
    uncertain: bool = False
    marked_trash: bool = False  # The server itself calls it Trash and nothing else; the role can come from the name
    marked_all: bool = False  # The same for a folder that shows the mail of all folders


def _unquote(value):
    return re.sub(r"\\(.)", r"\1", value[1:-1]) if value.startswith('"') else value


def _folders(provider):
    status, data = provider._conn.list()
    if status != "OK" or not isinstance(data, list):
        raise LiveLookupError("IMAP folder listing failed")
    found = {}
    status_folders = set()
    for row in data:
        if not isinstance(row, bytes):
            raise LiveLookupError("IMAP folder listing is incomplete")
        match = _LIST.fullmatch(row.decode("ascii"))
        if not match:
            raise LiveLookupError("IMAP folder listing is malformed")
        flags, delimiter, name = match.groups()
        name = _unquote(name)
        if not name or name in found or "\r" in name or "\n" in name:
            raise LiveLookupError("IMAP folder identity is malformed")
        attributes = set(flags.lower().split())
        if "\\noselect" in attributes:
            continue
        if attributes & roles.IMAP_STATUS_ATTRIBUTES:
            status_folders.add(name)
        current_roles = {roles.role_for_imap_folder("", flag, "") for flag in flags.split()} - {None}
        if not current_roles and not provider._is_gmail():  # Gmail marks its own folders; the others are user labels
            role = roles.role_for_imap_folder(name, flags, "" if delimiter == "NIL" else _unquote(delimiter))
            current_roles = {role} if role else set()
        if name.upper() == "INBOX":
            current_roles = {roles.INBOX}  # Also when the server marks it for another use
        unknown = {
            flag
            for flag in attributes
            if flag != "\\scheduled"
            and flag not in _NONSTATE_ATTRIBUTES
            and roles.role_for_imap_folder("", flag, "") is None
        }
        found[name] = _FolderState(
            frozenset(current_roles),
            "\\scheduled" in attributes,
            bool(unknown),
            "\\trash" in attributes and current_roles == {roles.TRASH},
            "\\all" in attributes,
        )
    if set(provider._active_exclude_folders) - found.keys():
        raise LiveLookupError("An Active exclusion names an unavailable IMAP folder")
    provider._status_folders = status_folders
    provider._live_folders = found
    return found


def _quote(folder):
    return '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _select(provider, folder, *, readonly=True, complete=False):
    """Open a folder and return its UIDVALIDITY. With complete, a folder that the server warns about is refused."""
    status, count = provider._conn.select(_quote(folder), readonly=readonly)
    provider._live_selected_count = number(count[0]) if status == "OK" and len(count) == 1 else None
    if status != "OK":
        raise LiveLookupError("IMAP folder selection failed")
    if complete and _has_warning(provider):
        raise LiveLookupError("The IMAP server gave a warning on opening a folder, so a message can be missing")
    status, data = provider._conn.response("UIDVALIDITY")
    if status != "UIDVALIDITY" or not isinstance(data, list) or len(data) != 1:
        raise LiveLookupError("IMAP UIDVALIDITY is unavailable")
    if not isinstance(data[0], bytes) or not re.fullmatch(rb"[1-9][0-9]*", data[0]):
        raise LiveLookupError("IMAP UIDVALIDITY is malformed")
    provider._live_selected_validity = data[0]
    if complete:
        require_same_uids(provider)
    return data[0].decode("ascii")


def require_same_uids(provider):
    """Refuse the open folder if the server announced another UIDVALIDITY since _select opened it."""
    # imaplib keeps what arrives with any command until the next select
    found = provider._conn.untagged_responses.get("UIDVALIDITY", [])
    if any(validity != provider._live_selected_validity for validity in found):
        raise LiveLookupError("IMAP UIDVALIDITY changed while the folder was open")


def server_features(provider):
    """Return what the server lists as its features after the sign-in, when the list can be longer."""
    if provider._conn is None:
        raise LiveLookupError("The IMAP account is not connected")
    status, data = provider._conn.capability()
    if status != "OK" or not data or not isinstance(data[-1], bytes):
        raise LiveLookupError("The IMAP server did not list its features")
    return set(data[-1].decode("ascii", "replace").upper().split())


def _counts_none(provider, criterion):
    """Whether the server states that a search of the open folder finds nothing."""
    if "ESEARCH" not in server_features(provider):
        return False
    conn = provider._conn
    tag = conn.tagpre + str(conn.tagnum).encode()  # imaplib gives this tag to the next command
    status, data = conn.uid("search", "RETURN (COUNT)", criterion)
    counts = conn.response("ESEARCH")[1]
    return (
        status == "OK"
        and data == [None]
        and not conn.untagged_responses.get("NO")
        and len(counts) == 1
        and isinstance(counts[0], bytes)
        and counts[0].upper() == b'(TAG "%s") UID COUNT 0' % tag
    )


def _has_warning(provider):
    """Whether the server added a warning to the last answer.

    A search can then have missed a message. The cause can also be harmless, such as a nearly full account.
    """
    # imaplib clears earlier warnings before each command, and its response() never returns one
    return bool(provider._conn.untagged_responses.get("NO"))


def _uids(provider, criterion="ALL", *, complete=False):
    """Search the open folder. With complete, a result that the server warns about is refused.

    Other callers must not take a message for absent if _has_warning is true after the search.
    """
    status, data = provider._conn.uid("search", None, criterion)
    if complete:
        if _has_warning(provider):
            raise LiveLookupError(_WARNED)
        require_same_uids(provider)
    # Some servers, such as iCloud, omit SEARCH data when nothing matches. A lost answer looks the same.
    if status == "OK" and data == [None]:
        if getattr(provider, "_live_selected_count", None) == 0 or _counts_none(provider, criterion):
            return []
    if status != "OK" or not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], bytes):
        raise LiveLookupError("IMAP search is incomplete")
    if not re.fullmatch(rb"(?:[1-9][0-9]*(?: [1-9][0-9]*)*)?", data[0]):
        raise LiveLookupError("IMAP search is malformed")
    values = [int(value) for value in data[0].split()]
    if len(values) != len(set(values)):
        raise LiveLookupError("IMAP search contains duplicate identities")
    return values


def number(value):
    """An IMAP number from 0 to 4294967295 that the server sent, or None if it is not one."""
    known = isinstance(value, bytes) and re.fullmatch(rb"0|[1-9][0-9]{0,9}", value)
    return int(value) if known and int(value) < 1 << 32 else None


def announced(conn, name):
    """The last EXISTS or UIDNEXT that the server sent for the open folder, or None. UIDNEXT cannot be 0."""
    value = number(conn.untagged_responses.get(name, [None])[-1])
    return value if value or name == "EXISTS" else None


def range_is_long(conn, first):
    """Whether a search from this UID on can find too many messages for one answer."""
    following = announced(conn, "UIDNEXT")
    # Half of the limit is left for mail that arrives before the search
    short = following is not None and following - first <= SEARCH_MESSAGES // 2
    return not short and (announced(conn, "EXISTS") or 0) > SEARCH_MESSAGES


def _only_grew(conn):
    """Whether no message left the open folder since it was opened, as far as the server told."""
    counts = [number(value) for value in conn.untagged_responses.get("EXISTS", [])]
    if not counts or None in counts or "EXPUNGE" in conn.untagged_responses:
        return False
    return counts == sorted(counts)


def search_in_parts(conn, criterion, search):
    """Call search for the open folder. Ask for ALL in as many parts as needed for answers that imaplib can read.

    The parts leave out mail that arrives meanwhile. It has higher UIDs, so the next run finds it.
    If a part came with a warning, or the parts can lack a message, the connection has a warning afterwards.
    """
    count = announced(conn, "EXISTS") or 0
    if criterion != "ALL" or count <= SEARCH_MESSAGES:
        return search(criterion)
    found, warnings = [], []
    for first in range(1, count + 1, SEARCH_MESSAGES):
        found += search(f"{first}:{min(first + SEARCH_MESSAGES - 1, count)}")
        warnings += conn.untagged_responses.get("NO", [])
        if not _only_grew(conn):  # Later messages moved up, and the server can refuse a number that is gone
            break
    if not lists_all(conn, found, count):
        warnings.append(b"The search did not find all messages")
    if warnings:
        conn.untagged_responses["NO"] = warnings
    return found


def _all_uids(provider, criterion="ALL", *, complete=False):
    """Like _uids, also for a folder with too many messages for one answer."""
    found = search_in_parts(provider._conn, criterion, lambda part: _uids(provider, part, complete=complete))
    if complete and _has_warning(provider):
        raise LiveLookupError(_WARNED)
    if len(found) != len(set(found)):
        raise LiveLookupError("IMAP search contains duplicate identities")
    return found


def lists_all(conn, uids, count=None):
    """Whether a search for all messages found this many or as many as the open folder has, in spite of a warning."""
    return _only_grew(conn) and len(set(uids)) >= (announced(conn, "EXISTS") if count is None else count)


def without_flags(answer):
    """Remove the flags from a FETCH answer, because a flag can have the name UID or RFC822.SIZE."""
    return _FLAGS.sub(b"", answer)


def _message_id(folder, validity, uid):
    value = json.dumps([folder, validity, uid], separators=(",", ":")).encode()
    return "imap:" + base64.urlsafe_b64encode(value).decode()


def is_cut_short(conn, uid, contents):
    """Whether the server has more of a message in the open folder than the contents that it sent.

    Needed only if the contents do not have the size that the server reports, or came with a warning.
    That proves nothing by itself, because some servers report a wrong size for a whole message.
    """
    try:
        status, data = conn.uid("fetch", str(uid), f"(BODY.PEEK[]<{len(contents)}.1>)")
    except imaplib.IMAP4.error:
        return False
    finally:
        # imaplib keeps the data of a refused request and would add it to the next answer
        conn.untagged_responses.pop("FETCH", None)
    if status != "OK" or not isinstance(data, list):
        return False
    for entry, rest in zip(data, [*data[1:], b""]):
        if isinstance(entry, tuple) and len(entry[1]) == 1 and isinstance(rest, bytes):
            # A server can count a string or quote it. imaplib gives what follows a counted one separately.
            entry = re.sub(rb"\{[0-9]+\}$", b'"?"', entry[0]) + rest
        byte = _BYTE_AT.search(entry) if isinstance(entry, bytes) else None
        if byte and int(byte[1]) == len(contents):
            attributes = entry[: byte.start()] + entry[byte.end() :]
            # A flag can have the name UID
            if {int(found) for found in re.findall(rb"\bUID ([0-9]+)", attributes, re.IGNORECASE)} == {uid}:
                return True
    return False


def _split_contents(entry, rest):
    """Return what the server sent before and after the contents of a message as one answer, and the contents."""
    if not isinstance(entry, tuple) or len(entry) != 2 or not isinstance(entry[1], bytes) or not entry[1]:
        raise LiveLookupError("IMAP message content is unavailable")
    entry, content = entry
    literal = re.search(rb"BODY\[\] \{([0-9]+)\}$", entry) if isinstance(entry, bytes) else None
    if literal is None or int(literal[1]) != len(content):
        raise LiveLookupError("IMAP message content is incomplete")
    # Otherwise the contents end with a part of what should follow them
    if not isinstance(rest, bytes) or not rest.startswith((b" ", b")")):
        raise LiveLookupError("IMAP literal framing is incomplete")
    return entry[: literal.start()] + rest, content


def _parse_message(provider, folder, validity, folder_state, entry, *, content=None):
    gmail = provider._is_gmail()
    if not isinstance(entry, bytes):
        raise LiveLookupError("IMAP fetch metadata is malformed")
    if not re.match(rb"[1-9][0-9]* \(", entry) or not entry.endswith(b")"):
        raise LiveLookupError("IMAP fetch framing is malformed")
    metadata = re.sub(rb'"(?:[^"\\]|\\.)*"', lambda match: b" " * len(match[0]), entry)
    label_match = None
    if gmail:
        label_start = re.search(rb"\bX-GM-LABELS \(", metadata)
        if label_start:
            label_match = re.compile(rb'\bX-GM-LABELS \(((?:"(?:[^"\\]|\\.)*"|[^)])*)\)').match(
                entry, label_start.start()
            )
        if label_match:
            metadata = metadata[: label_match.start()] + b" " * len(label_match[0]) + metadata[label_match.end() :]
    outside_labels = entry
    if label_match:
        outside_labels = entry[: label_match.start()] + entry[label_match.end() :]
    if b'"' in outside_labels:
        raise LiveLookupError("IMAP fetch attributes are malformed")
    flags = re.search(rb"\bFLAGS \(([^)]*)\)", metadata)
    if flags:
        metadata = metadata[: flags.start()] + b" " * len(flags[0]) + metadata[flags.end() :]
    identities = re.findall(rb"\bUID ([1-9][0-9]*)\b", metadata)
    if len(identities) != 1 or flags is None:
        raise LiveLookupError("IMAP current identity or flags are unavailable")
    uid = int(identities[0])
    current_roles = set() if gmail else set(folder_state.roles)
    flag_set = set(flags[1].decode("ascii").lower().split())
    if "\\draft" in flag_set:
        current_roles.add(roles.DRAFTS)
    if "\\deleted" in flag_set:
        current_roles.add(roles.TRASH)
    message_id = _message_id(folder, validity, uid)
    token, thread_id = message_id, None
    labels = [folder]
    unfinished = folder_state.unfinished or "$submitpending" in flag_set
    uncertain = folder_state.uncertain or _has_unknown_flag(flag_set)
    if gmail:
        gmail_id = re.search(rb"\bX-GM-MSGID ([1-9][0-9]*)\b", metadata)
        thread = re.search(rb"\bX-GM-THRID ([1-9][0-9]*)\b", metadata)
        if gmail_id is None or thread is None or label_match is None:
            raise LiveLookupError("Gmail IMAP identity or labels are unavailable")
        token = "gmail:" + format(int(gmail_id[1]), "x")
        thread_id = format(int(thread[1]), "x")
        label_text = label_match[1].decode("ascii")
        parts = re.findall(_STRING, label_text)
        if " ".join(parts) != label_text:
            raise LiveLookupError("Gmail IMAP labels are malformed")
        labels = [_unquote(value) for value in parts]
        if not (folder_state.unfinished or folder_state.uncertain or roles.ALL in folder_state.roles):
            # Gmail leaves out the label of the folder that is open
            own = (label for label, role in _GMAIL_ROLES.items() if role in folder_state.roles)
            labels = list(dict.fromkeys([*labels, next(own, folder)]))
        current_roles.update(_GMAIL_ROLES[label] for label in labels if label in _GMAIL_ROLES)
        uncertain = uncertain or any(
            label.startswith("\\") and label not in _GMAIL_ROLES and label not in _GMAIL_NONSTATE for label in labels
        )
    remaining = re.sub(rb"^[1-9][0-9]* \(", b"", metadata)
    remaining = re.sub(rb"\bUID [1-9][0-9]*\b", b"", remaining, count=1)
    if gmail:
        remaining = re.sub(rb"\bX-GM-MSGID [1-9][0-9]*\b", b"", remaining, count=1)
        remaining = re.sub(rb"\bX-GM-THRID [1-9][0-9]*\b", b"", remaining, count=1)
    remaining = re.sub(rb"\)$", b"", remaining)
    doubt = None
    if content is not None:
        size = re.search(rb"\bRFC822\.SIZE ([0-9]+)\b", remaining, re.IGNORECASE)
        if size:
            remaining = remaining[: size.start()] + remaining[size.end() :]
        if size is None or int(size[1]) != len(content):
            doubt = _WRONG_SIZE
    if remaining.strip():
        raise LiveLookupError("IMAP fetch attributes are malformed")
    current_roles = frozenset(current_roles)
    state = message_state(current_roles, unfinished=unfinished, uncertain=uncertain)
    return LiveMessage(
        message_id,
        tuple(provider._archive_labels(labels)),
        current_roles,
        state,
        token,
        thread_id,
        content,
        "IMAP message state is unrecognized" if state == "unknown" else None,
        not roles.lists_folder(provider._exclude_folders, folder),
        content_revision=message_id,
        active_allowed=not set(_scope_names(provider, folder, labels)).intersection(provider._active_exclude_folders),
        active_scope=_scope_names(provider, folder, labels),
        raw_doubt=doubt,
    )


def _scope_names(provider, folder, labels):
    names = [folder]
    for label in labels:
        role = _GMAIL_ROLES.get(label) if provider._is_gmail() else None
        if role and role != roles.ALL:
            names.extend(name for name, state in getattr(provider, "_live_folders", {}).items() if role in state.roles)
        else:
            names.append(label)
    folders = getattr(provider, "_live_folders", {})
    if folder in folders and roles.ALL in folders[folder].roles:
        concrete = [name for name in names[1:] if name in folders and roles.ALL not in folders[name].roles]
        if concrete:
            names.remove(folder)
    return tuple(dict.fromkeys(names))


def entry_in_scope(provider, entry):
    scopes = entry.get("active_scope") or []
    if scopes:
        return not set(scopes).intersection(provider._active_exclude_folders)
    if set(entry.get("labels") or []).intersection(provider._active_exclude_folders):
        return False
    try:
        folder, _, _ = _locator(entry.get("provider_id"))
    except Exception:
        return False
    return folder not in provider._active_exclude_folders


def _can_be_unfinished(update, uids):
    """Whether a flag update makes one of these messages a draft or deleted. It can lack the UID."""
    flags = set(_FLAGS.search(update[0])[0][7:-1].decode("ascii", "replace").lower().split())
    named = int(update[1] or update[2] or 0)
    return (not named or named in uids) and (
        bool(flags & {"\\draft", "\\deleted", "$submitpending"}) or _has_unknown_flag(flags)
    )


def _fetch_many(provider, folder, validity, uids, folder_state, *, raw=False, final=False):
    """Read messages of the open folder. With final, a flag update that can make one unfinished is an error."""
    fields = "UID FLAGS"
    if provider._is_gmail():
        fields += " X-GM-MSGID X-GM-THRID X-GM-LABELS"
    if raw:
        fields += " RFC822.SIZE BODY.PEEK[]"
    status, data = provider._conn.uid("fetch", ",".join(map(str, uids)), "(" + fields + ")")
    if status != "OK" or not isinstance(data, list):
        raise LiveLookupError("IMAP fetch failed")
    warned = raw and provider._conn.untagged_responses.get("NO")
    expected = {_message_id(folder, validity, uid): uid for uid in uids}
    found = {}
    sizes_apart = {}
    index = 0
    while index < len(data):
        entry = data[index]
        update = _FLAG_UPDATE.fullmatch(entry) if isinstance(entry, bytes) else None
        if final and update and _can_be_unfinished(update, uids):
            raise LiveLookupError("The IMAP server reported new flags during the last check")
        # Without more fields, a requested row looks the same
        if update and (fields != "UID FLAGS" or int(update[1] or update[2] or 0) not in uids):
            index += 1
            continue
        if raw and isinstance(entry, bytes):
            apart = _SIZE_APART.fullmatch(without_flags(entry))
            if apart:
                sizes_apart.setdefault(int(apart[1] or apart[3] or 0), set()).add(int(apart[2]))
                index += 1
                continue
        content = None
        if raw:
            index += 1
            entry, content = _split_contents(entry, data[index] if index < len(data) else None)
        message = _parse_message(provider, folder, validity, folder_state, entry, content=content)
        if message.message_id not in expected:
            raise LiveLookupError("IMAP fetch returned another identity")
        uid = expected[message.message_id]
        found[uid] = LiveLookupError("IMAP fetch returned a duplicate identity") if uid in found else message
        index += 1
    for uid, message in found.items():
        if isinstance(message, Exception):
            continue
        doubt = "The server gave a warning with the message contents" if warned else message.raw_doubt
        if not doubt and uid in sizes_apart and sizes_apart[uid] != {len(message.raw)}:
            doubt = _WRONG_SIZE
        if doubt:
            cut_short = is_cut_short(provider._conn, uid, message.raw)
            found[uid] = LiveLookupError(CUT_SHORT) if cut_short else replace(message, raw_doubt=doubt)
    return {uid: found.get(uid, LiveLookupError("IMAP fetch is incomplete")) for uid in uids}


def _check_scheduled(provider, found):
    """Mark the messages of the open folder as Active that Gmail will send later, in a result of _fetch_many."""
    uids = [uid for uid, message in found.items() if isinstance(message, LiveMessage) and message.state == "eligible"]
    if not uids or not provider._is_gmail():
        return found

    def search(criterion):
        result = set(_uids(provider, f"UID {','.join(map(str, uids))} {criterion}"))
        require_same_uids(provider)
        return result

    finished, scheduled = set(), set()
    # A message that neither search finds is gone, or the server left it out of a result
    missed = LiveLookupError("Gmail did not show whether the message is scheduled")
    try:
        finished = search(f"UNDRAFT NOT {_SCHEDULED}")  # Cancelling Schedule send makes the message a draft
        if not finished.issuperset(uids):
            scheduled = search(_SCHEDULED)
    except ConnectionLost:
        raise
    except Exception as error:
        missed = error
    for uid in uids:
        if uid in scheduled:
            found[uid] = replace(found[uid], state="active")
        elif uid not in finished:
            found[uid] = missed
    return found


def _drop_flag_updates(provider):
    """Forget flag updates that came with a search. imaplib would add them to the answer of the next FETCH."""
    provider._conn.untagged_responses.pop("FETCH", None)


def _folder_messages(provider, folder, folder_state, *, on_checked=None):
    validity = _select(provider, folder)
    uids = _all_uids(provider)
    _drop_flag_updates(provider)
    yield from _metadata_messages(
        provider, folder, validity, folder_state, uids, on_checked=on_checked, check_scheduled=True
    )


def _metadata_messages(provider, folder, validity, folder_state, uids, *, on_checked=None, check_scheduled=False):
    """Keep each metadata request bounded while retaining successful batches."""
    from ownmail.providers.imap import FETCH_BATCH_SIZE

    for offset in range(0, len(uids), FETCH_BATCH_SIZE):
        batch = uids[offset : offset + FETCH_BATCH_SIZE]
        try:
            fetched = _fetch_many(provider, folder, validity, batch, folder_state)
            if check_scheduled:
                fetched = _check_scheduled(provider, fetched)
        except ConnectionLost:
            raise
        except Exception as error:
            fetched = dict.fromkeys(batch, error)
        for uid in batch:
            if on_checked:
                on_checked()
            yield fetched[uid]


def _find_members(provider, folder, folder_state, tokens, criterion):
    """Return which of these Gmail messages are in the folder. The criterion searches for them."""
    validity = _select(provider, folder, complete=True)
    uids = set(_uids(provider, criterion))
    warned = _has_warning(provider)
    if warned:
        # The number of messages shows whether a list of all of them is complete in spite of the warning
        every = _all_uids(provider)
        if not lists_all(provider._conn, every):
            raise LiveLookupError(_WARNED)
        uids.update(every)
    found = set()
    for message in _metadata_messages(provider, folder, validity, folder_state, sorted(uids)):
        if isinstance(message, Exception):
            raise message
        if message.identity_token in tokens:
            found.add(message.identity_token)
        elif not warned:
            raise LiveLookupError("IMAP membership lookup returned another identity")
    return found


def _live_fingerprint(provider):
    return capture.fingerprint(provider._filter_fingerprint(), "active-selection-v2")


def _capture_cursor(provider, sync_state):
    try:
        prior = capture.load(sync_state)
        cursor = json.loads(prior.cursor) if prior.cursor else {}
        if prior.stale(_live_fingerprint(provider)) or not isinstance(cursor, dict):
            return {}, frozenset()
        for folder, value in cursor.items():
            if (
                not isinstance(folder, str)
                or not isinstance(value, dict)
                or type(value.get("max_uid")) is not int
                or value["max_uid"] < 0
                or (
                    value.get("uidvalidity") is not None
                    and (
                        not isinstance(value["uidvalidity"], str)
                        or not re.fullmatch(r"[1-9][0-9]*", value["uidvalidity"])
                    )
                )
            ):
                return {}, frozenset()
        for value in prior.excluded:
            if not isinstance(value, str):
                return {}, frozenset()
            if provider._is_gmail():
                if not re.fullmatch(r"gmail:[0-9a-f]+", value):
                    return {}, frozenset()
            else:
                _locator(value)
        return cursor, prior.excluded
    except (TypeError, ValueError, AttributeError, LiveLookupError):
        return {}, frozenset()


def _active_uids(provider, folder, folder_state, *, complete=False):
    """Search current unfinished state; None requires a complete metadata scan."""
    if provider._is_gmail() and (folder_state.unfinished or folder_state.uncertain):
        return None
    if folder in provider._active_exclude_folders or folder_state.roles & {roles.TRASH, roles.SPAM}:
        return []
    if folder_state.unfinished or folder_state.uncertain or folder_state.roles & {roles.INBOX, roles.DRAFTS}:
        return None
    try:
        status, data = provider._conn.response("FLAGS")
        if status != "FLAGS" or not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], bytes):
            return None
        text = data[0].decode("ascii")
        if not re.fullmatch(r"\((?:[^\s(){}%*\"\x00-\x1f\x7f]+(?: [^\s(){}%*\"\x00-\x1f\x7f]+)*)?\)", text):
            return None
        if _has_unknown_flag(text[1:-1].lower().split()):
            return None
    except (AttributeError, TypeError, ValueError, UnicodeError):
        return None
    try:
        selected = set(_uids(provider, "DRAFT", complete=complete))
        selected.update(_uids(provider, "KEYWORD $submitpending", complete=complete))
        if provider._is_gmail():
            selected.update(_uids(provider, 'X-GM-RAW "in:inbox OR in:scheduled"'))
        return sorted(selected)
    except ConnectionLost:
        raise
    except Exception:
        return None


def _pending_uids(provider, folder, validity, pending, *, all_mail, selected):
    """Return the UIDs found, the identities expected for them, and an error if the search can have missed one."""
    from ownmail.providers.imap import FETCH_BATCH_SIZE

    criteria = []
    if provider._is_gmail():
        if all_mail is not None and folder != all_mail:
            return set(), {}, None
        tokens = sorted(token for token in pending if re.fullmatch(r"gmail:[0-9a-f]+", token))
        for start in range(0, len(tokens), FETCH_BATCH_SIZE):
            batch = tokens[start : start + FETCH_BATCH_SIZE]
            terms = ["X-GM-MSGID " + str(int(token[6:], 16)) for token in batch]
            criteria.append(("OR " * (len(terms) - 1) + " ".join(terms), set(batch)))
    else:
        uids = []
        for token in pending:
            saved_folder, saved_validity, uid = _locator(token)
            if (saved_folder, saved_validity) == (folder, validity) and uid not in selected:
                uids.append(uid)
        for start in range(0, len(uids), FETCH_BATCH_SIZE):
            batch = uids[start : start + FETCH_BATCH_SIZE]
            criteria.append(("UID " + ",".join(map(str, batch)), set(batch)))
    found, expected, missed = set(), {}, None
    for criterion, identities in criteria:
        try:
            values = set(_uids(provider, criterion))
        except LiveLookupError as error:
            missed = error
            continue
        if _has_warning(provider) and len(values) < len(identities):
            missed = LiveLookupError(_WARNED)
        if values & found or (not provider._is_gmail() and not values.issubset(identities)):
            raise LiveLookupError("IMAP pending lookup returned another identity")
        if provider._is_gmail():
            expected.update(dict.fromkeys(values, identities))
        found.update(values)
    return found, expected, missed


def _incremental_folder(provider, folder, folder_state, prior, next_cursor, *, all_mail, pending, on_checked=None):
    validity = _select(provider, folder)
    saved = prior.get(folder, {})
    watermark = saved.get("max_uid", 0) if saved.get("uidvalidity") == validity else 0
    active = _active_uids(provider, folder, folder_state)
    from_start = not watermark or active is None
    list_all = from_start or range_is_long(provider._conn, watermark + 1)
    found = _all_uids(provider) if list_all else _uids(provider, f"UID {watermark + 1}:*")
    incomplete = None
    if _has_warning(provider):
        every = found if list_all else _all_uids(provider)
        if lists_all(provider._conn, every):
            found = every  # A message that is only in the range arrived since. Others before it can be missing
        else:
            incomplete = LiveLookupError(_WARNED)
            found = sorted({*found, *every})
    arrivals = found if from_start else [uid for uid in found if uid > watermark]
    next_cursor[folder] = {"max_uid": max([watermark, *arrivals]), "uidvalidity": validity}
    candidates = set(arrivals) | set(active or ())
    recovered, expected, missed = _pending_uids(
        provider, folder, validity, pending, all_mail=all_mail, selected=candidates
    )
    candidates.update(recovered)
    _drop_flag_updates(provider)
    for message in _metadata_messages(
        provider, folder, validity, folder_state, sorted(candidates), on_checked=on_checked, check_scheduled=True
    ):
        if not isinstance(message, Exception):
            uid = _locator(message.message_id)[2]
            if uid in expected and message.identity_token not in expected[uid]:
                message = LiveLookupError("Gmail pending lookup returned another identity")
            elif uid <= watermark and message.state == "eligible" and message.identity_token not in pending:
                # A fallback scan checks state without redownloading completed history.
                continue
        yield message
    if missed or incomplete:
        yield missed or incomplete  # Keeps the saved position and the pending messages for the next run


def _membership_state(message, memberships, *, failed=False):
    if message.state != "eligible" or not message.identity_token.startswith("gmail:"):
        return message
    states = memberships.get(message.identity_token, [])
    if any(state.unfinished for state in states):
        return replace(message, state="active", reason=None)
    if failed or any(state.uncertain for state in states):
        return replace(message, state="unknown", reason="IMAP mailbox state lookup failed")
    return message


def list_messages(provider, *, on_progress=None, incremental=False, sync_state=None, is_owned=None) -> LiveSnapshot:
    """List selectable folders without capture filters or header deduplication."""
    result = LiveSnapshot(provider.source_name, provider.account)
    failed = False
    membership_failed = False
    memberships = {}
    seen = {}
    checked = 0

    def metadata_checked():
        nonlocal checked
        checked += 1
        if on_progress:
            on_progress(checked)

    try:
        folders = _folders(provider)
        failed = _has_warning(provider)  # A folder can be missing, and its messages would look gone
        all_mail = next((name for name, state in folders.items() if roles.ALL in state.roles), None)
        prior, pending = _capture_cursor(provider, sync_state)
        next_cursor = {}
        for folder, folder_state in sorted(folders.items(), key=lambda item: roles.ALL not in item[1].roles):
            exceptional = folder_state.unfinished or folder_state.uncertain
            try:
                if on_progress:
                    on_progress(checked)
                messages = (
                    _incremental_folder(
                        provider,
                        folder,
                        folder_state,
                        prior,
                        next_cursor,
                        all_mail=all_mail if provider._is_gmail() else None,
                        pending=pending,
                        on_checked=metadata_checked,
                    )
                    if incremental
                    else _folder_messages(provider, folder, folder_state, on_checked=metadata_checked)
                )
                for message in messages:
                    if isinstance(message, Exception):
                        failed = True
                        membership_failed |= exceptional
                        continue
                    if exceptional:
                        memberships.setdefault(message.identity_token, []).append(folder_state)
                    if message.state == "eligible" and not message.active_allowed and is_owned and is_owned(message):
                        continue
                    previous_index = seen.get(message.identity_token)
                    if previous_index is not None:
                        previous = result.messages[previous_index]
                        if previous.roles != message.roles or set(previous.labels) != set(message.labels):
                            failed = True
                        priority = {"eligible": 0, "unknown": 1, "active": 2, "discarded": 3}
                        if (priority[message.state], message.active_allowed) > (
                            priority[previous.state],
                            previous.active_allowed,
                        ):
                            result.messages[previous_index] = message
                        continue
                    seen[message.identity_token] = len(result.messages)
                    result.messages.append(message)
            except ConnectionLost:
                raise
            except Exception:
                failed = True
                membership_failed |= exceptional
        result.messages[:] = [
            _membership_state(message, memberships, failed=membership_failed) for message in result.messages
        ]
        proposed = (
            capture.dump(
                capture.CaptureState(
                    cursor=json.dumps(next_cursor),
                    excluded=frozenset(
                        message.identity_token for message in result.messages if message.state in {"active", "unknown"}
                    ),
                    fingerprint=_live_fingerprint(provider),
                )
            )
            if incremental and not failed
            else None
        )
        return replace(
            result,
            complete=not failed,
            reason="Some IMAP messages could not be checked" if failed else None,
            sync_state=proposed,
        )
    except ConnectionLost:
        raise
    except Exception:
        return replace(result, reason="IMAP live enumeration failed")


def _locator(message_id):
    if not isinstance(message_id, str) or not message_id.startswith("imap:"):
        raise LiveLookupError("Missing IMAP identity")
    folder, validity, uid = json.loads(base64.b64decode(message_id[5:], altchars=b"-_", validate=True))
    if (
        not isinstance(folder, str)
        or not folder
        or "\r" in folder
        or "\n" in folder
        or not isinstance(validity, str)
        or not re.fullmatch(r"[1-9][0-9]*", validity)
        or type(uid) is not int
        or uid <= 0
    ):
        raise LiveLookupError("Invalid IMAP identity")
    return folder, validity, uid


def is_message_id(value):
    """Whether a value is a live ID, with a folder, UIDVALIDITY and UID."""
    try:
        return bool(_locator(value))
    except (LiveLookupError, TypeError, ValueError):
        return False


def saved_locator(provider_id):
    """The folder, UIDVALIDITY and UID in "folder:uid" or "folder:uid@uidvalidity", or None for another ID."""
    match = re.fullmatch(r"(.+):([0-9]+)(?:@([0-9]+))?", provider_id, re.DOTALL)
    return (match[1], match[3], int(match[2])) if match else None


def locate(message_id):
    """The folder, UIDVALIDITY and UID in a live or saved ID, or None for another ID."""
    return _locator(message_id) if is_message_id(message_id) else saved_locator(message_id)


def names_saved(message_id, provider_id):
    """Whether a live ID has the folder and UID of a saved one, and its UIDVALIDITY if that is known."""
    if not is_message_id(message_id):
        return False
    folder, validity, uid = _locator(message_id)
    return saved_locator(provider_id) in {(folder, validity, uid), (folder, None, uid)}


def composite_id(message_id):
    """The "folder:uid@uidvalidity" form of a live ID."""
    folder, validity, uid = _locator(message_id)
    return f"{folder}:{uid}@{validity}"


def _with_folder_names(message, folders):
    """Replace Gmail's system labels with folder names: \\Sent becomes, for example, [Gmail]/Sent Mail."""
    names = {
        label: name for label, role in _GMAIL_ROLES.items() for name, state in folders.items() if role in state.roles
    }
    return replace(message, labels=tuple(names.get(label, label) for label in message.labels))


def read_saved_messages(provider, provider_ids):
    """Read the messages that saved IDs name now; the caller must compare their contents.

    A short ID has no UIDVALIDITY, so in a rebuilt folder it can name another message.
    The versions that saved these IDs used folder names as labels, also for Gmail.
    """
    result, message_ids, current = {}, {}, {}
    try:
        folders = _folders(provider)
        no_folder = LiveLookupError(_FOLDERS_WARNED) if _has_warning(provider) else None
    except ConnectionLost:
        raise
    except Exception as error:
        raise LiveLookupError("IMAP folder listing failed") from error
    for provider_id in provider_ids:
        locator = saved_locator(provider_id)
        if locator is None:
            result[provider_id] = LiveLookupError("Missing IMAP identity")
            continue
        folder, validity, uid = locator
        if folder not in folders:
            result[provider_id] = no_folder
            continue
        if provider._is_gmail() and roles.ALL not in folders[folder].roles:
            result[provider_id] = IdentityLost("Saved from a label folder; cleanup needs the copy in All Mail")
            continue
        try:
            if folder not in current:
                current[folder] = _select(provider, folder)
            message_ids[provider_id] = _message_id(folder, validity or current[folder], uid)
        except (LiveLookupError, imaplib.IMAP4.error) as error:
            result[provider_id] = error
    messages = read_messages(provider, list(message_ids.values())) if message_ids else {}
    if provider._is_gmail():
        for message_id, message in messages.items():
            if isinstance(message, LiveMessage):
                messages[message_id] = _with_folder_names(message, folders)
    return result | {provider_id: messages[message_id] for provider_id, message_id in message_ids.items()}


def read_messages(provider, message_ids):
    """Read bounded bodies and fresh lifecycle metadata in each selected folder."""
    from ownmail.providers.imap import FETCH_BODY_BATCH_SIZE

    result = {}
    groups = {}
    for message_id in message_ids:
        try:
            folder, validity, uid = _locator(message_id)
            groups.setdefault((folder, validity), {})[uid] = message_id
        except Exception:
            result[message_id] = LiveLookupError("Invalid IMAP identity")
    try:
        folders = _folders(provider)
        no_folder = LiveLookupError(_FOLDERS_WARNED) if _has_warning(provider) else None
    except ConnectionLost:
        raise
    except Exception as error:
        for message_id in message_ids:
            result[message_id] = LiveLookupError("IMAP folder listing failed")
            result[message_id].__cause__ = error
        return result
    exceptional = {folder: state for folder, state in folders.items() if state.unfinished or state.uncertain}
    needs_state_check = provider._is_gmail() and exceptional
    checked_groups = []
    for (folder, validity), ids in groups.items():
        try:
            if folder not in folders:
                result.update(dict.fromkeys(ids.values(), no_folder))
                continue
            if _select(provider, folder) != validity:
                raise IdentityLost("IMAP UIDVALIDITY changed; prior identity is unverified")
            warned = _has_warning(provider)
            too_large = {uid: error for uid, message_id in ids.items() if (error := provider.too_large(message_id))}
            result.update({ids[uid]: error for uid, error in too_large.items()})
            uids = [uid for uid in ids if uid not in too_large]
            for offset in range(0, len(uids), FETCH_BODY_BATCH_SIZE):
                batch = uids[offset : offset + FETCH_BODY_BATCH_SIZE]
                try:
                    present = _uids(provider, "UID " + ",".join(map(str, batch)))
                    if not set(present).issubset(batch):
                        raise LiveLookupError("IMAP lookup returned another identity")
                    absent = LiveLookupError(_WARNED) if warned or _has_warning(provider) else None
                    fetched = (
                        _fetch_many(provider, folder, validity, present, folders[folder], raw=True) if present else {}
                    )
                    fetched = _check_scheduled(provider, fetched)
                    result.update({ids[uid]: fetched.get(uid, absent) for uid in batch})
                except ConnectionLost:
                    raise
                except Exception as error:
                    result.update(dict.fromkeys((ids[uid] for uid in batch), error))
            checked_groups.append((folder, validity, ids))
        except ConnectionLost as error:
            if not needs_state_check:
                error.results = result
            raise
        except Exception as error:
            result.update(dict.fromkeys(ids.values(), error))
    if needs_state_check:
        try:
            memberships = {}
            tokens = {
                message.identity_token
                for message in result.values()
                if isinstance(message, LiveMessage) and message.state == "eligible"
            }
            token_list = sorted(tokens)
            for offset in range(0, len(token_list), FETCH_BODY_BATCH_SIZE):
                batch_tokens = token_list[offset : offset + FETCH_BODY_BATCH_SIZE]
                criterion = ""
                for token in reversed(batch_tokens):
                    key = "X-GM-MSGID " + str(int(token.removeprefix("gmail:"), 16))
                    criterion = "OR " + key + " " + criterion if criterion else key
                for folder, state in exceptional.items():
                    for token in _find_members(provider, folder, state, batch_tokens, criterion):
                        memberships.setdefault(token, []).append(state)
            for message_id, message in result.items():
                if isinstance(message, LiveMessage):
                    result[message_id] = _membership_state(message, memberships)
        except ConnectionLost:
            raise
        except Exception as error:
            for message_id, message in result.items():
                if isinstance(message, LiveMessage) and message.state == "eligible":
                    result[message_id] = error
        for folder, validity, ids in checked_groups:
            try:
                if _select(provider, folder) != validity:
                    raise LiveLookupError("IMAP UIDVALIDITY changed during state checks")
            except ConnectionLost:
                raise
            except Exception as error:
                result.update(dict.fromkeys(ids.values(), error))
    return result


def read_message(provider, message_id: str) -> LiveMessage | None:
    """Confirm UID identity before reading; partial protocol responses retain cache."""
    try:
        result = read_messages(provider, [message_id])[message_id]
        if isinstance(result, Exception):
            raise result
        return result
    except (LiveLookupError, ConnectionLost):
        raise
    except Exception as error:
        raise LiveLookupError("IMAP live lookup failed") from error


def check_inbox(provider, position: dict | None) -> tuple[bool, dict]:
    """Compare Inbox's counts with a position; read no message.

    A new message raises the next UID, and one that leaves lowers the number of messages.
    """
    status, data = provider._conn.status("INBOX", "(MESSAGES UIDNEXT UIDVALIDITY)")
    text = b" ".join(part for part in data if isinstance(part, bytes)).upper()
    current = dict(re.findall(rb"\b(MESSAGES|UIDNEXT|UIDVALIDITY) ([0-9]+)", text)) if status == "OK" else {}
    if len(current) != 3:
        raise LiveLookupError("IMAP Inbox status is unavailable")
    return current != position, current
