"""Read-only observations of mail that remains under server authority."""

from dataclasses import dataclass, field

from ownmail import roles


class LiveLookupError(RuntimeError):
    """Current state could not be established; retain any cached copy."""


class MessageTooLarge(LiveLookupError):
    """The message is larger than the configured limit, so its contents were not requested."""


class IdentityLost(LiveLookupError):
    """The server no longer knows the message by its saved identity, and a retry cannot change that."""


@dataclass(frozen=True)
class LiveMessage:
    """One current remote copy; identity is scoped by source and account.

    Unknown finished state remains live and must never authorize capture.
    Labels describe the configured saved snapshot; roles always describe the
    fresh server state, including when label saving is disabled.
    A content revision permits reuse only when the same scoped identity and
    locator still guarantee the same bytes. None does not authorize reuse.
    A raw_doubt says why raw can be only a part of the message. Such a copy can
    be saved, but it must never authorize a change on the server.
    """

    message_id: str
    labels: tuple[str, ...] = ()
    roles: frozenset[str] = frozenset()
    state: str = "unknown"
    identity_token: str = ""
    thread_id: str | None = None
    raw: bytes | None = None
    reason: str | None = None
    download_allowed: bool = True
    content_revision: str | None = None
    active_allowed: bool = True
    active_scope: tuple[str, ...] = ()
    raw_doubt: str | None = None


@dataclass(frozen=True)
class LiveSnapshot:
    """A mailbox enumeration, with partial results explicitly marked."""

    source_name: str
    account: str
    messages: list[LiveMessage] = field(default_factory=list)
    complete: bool = False
    reason: str | None = None
    sync_state: str | None = None


def message_state(current_roles: frozenset[str], *, unfinished: bool = False, uncertain: bool = False) -> str:
    """Classify verified current metadata independently of download preferences.

    Providers must report unavailable or unrecognized state as uncertain.
    Explicit queued or scheduled state stays Active without becoming Drafts.
    """
    if current_roles.intersection({roles.TRASH, roles.SPAM}):
        return "discarded"
    if unfinished or current_roles.intersection({roles.INBOX, roles.DRAFTS}):
        return "active"
    return "unknown" if uncertain else "eligible"
