"""Fresh Gmail lifecycle reads, independent of capture filters and cursors.

Capture follows current reported roles. Unrecognized system labels remain
unconfirmed; the public API does not specify every scheduled-mail state.
"""

import base64
import time
from dataclasses import replace

from googleapiclient.errors import HttpError

from ownmail import roles
from ownmail.live import LiveLookupError, LiveMessage, LiveSnapshot, message_state

# Gmail recommends no more than 50 calls per batch to limit throttling.
LIVE_BATCH_SIZE = 50

KNOWN_SYSTEM_LABELS = frozenset(
    {
        "SENT",
        "INBOX",
        "DRAFT",
        "TRASH",
        "SPAM",
        "UNREAD",
        "STARRED",
        "IMPORTANT",
        "CATEGORY_PERSONAL",
        "CATEGORY_SOCIAL",
        "CATEGORY_PROMOTIONS",
        "CATEGORY_UPDATES",
        "CATEGORY_FORUMS",
    }
)


def _catalog(provider) -> dict[str, tuple[str, str]]:
    response = provider._service.users().labels().list(userId="me").execute()
    if not isinstance(response, dict) or not isinstance(response.get("labels"), list):
        raise LiveLookupError("Gmail label catalog is unavailable")
    labels = {}
    for label in response["labels"]:
        if (
            not isinstance(label, dict)
            or not isinstance(label.get("id"), str)
            or not label["id"]
            or not isinstance(label.get("name"), str)
            or not label["name"]
            or label.get("type") not in {"system", "user"}
            or label["id"] in labels
        ):
            raise LiveLookupError("Gmail label catalog is malformed")
        labels[label["id"]] = (label["name"], label["type"])
    for name in provider._active_exclude_labels:
        matches = [label_id for label_id, (label_name, _) in labels.items() if label_name == name]
        if len(matches) != 1:
            raise LiveLookupError(f"Active exclusion label is unavailable or ambiguous: {name}")
    return labels


def _message(provider, response, message_id, catalog=None, *, raw=False):
    if (
        not isinstance(response, dict)
        or response.get("id") != message_id
        or not isinstance(response.get("threadId"), str)
        or not response["threadId"]
    ):
        raise LiveLookupError("Gmail message identity is unavailable")
    label_ids = response.get("labelIds", [])
    if not isinstance(label_ids, list) or any(not isinstance(label, str) or not label for label in label_ids):
        raise LiveLookupError("Gmail message labels are malformed")
    revision = response.get("historyId")
    if "historyId" in response and (
        not isinstance(revision, str) or not revision.isascii() or not revision.isdecimal()
    ):
        raise LiveLookupError("Gmail message revision is malformed")
    if catalog is None:
        catalog = _catalog(provider)
    active_scope = tuple(catalog[label][0] for label in label_ids if label in catalog)
    current_roles = frozenset(role for label in label_ids if (role := roles.role_for_gmail_label(label)))
    unknown = any(
        label not in KNOWN_SYSTEM_LABELS and (catalog or {}).get(label, (None, None))[1] != "user"
        for label in label_ids
    )
    state = message_state(current_roles, uncertain=unknown)
    labels = []
    if provider._include_labels:
        for label in label_ids:
            if label in roles.GMAIL_STATUS_LABELS:
                continue
            if label not in catalog:
                raise LiveLookupError("Required Gmail label names are unavailable")
            labels.append(catalog[label][0])
    content = None
    if raw and state != "discarded":
        encoded = response.get("raw")
        if not isinstance(encoded, str) or not encoded:
            raise LiveLookupError("Gmail message content is unavailable")
        try:
            content = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
        except (ValueError, TypeError) as error:
            raise LiveLookupError("Gmail message content is malformed") from error
    return LiveMessage(
        message_id,
        tuple(labels),
        current_roles,
        state,
        "gmail:" + message_id,
        response["threadId"],
        content,
        "An unrecognized Gmail system label needs interpretation" if state == "unknown" else None,
        content_revision=revision,
        active_allowed=not provider._active_exclude_labels.intersection(active_scope),
        active_scope=active_scope,
    )


def read_message(provider, message_id: str) -> LiveMessage | None:
    """Read content and current labels together; only a 404 confirms absence."""
    try:
        if not isinstance(message_id, str) or not message_id.strip():
            raise LiveLookupError("Missing Gmail message identity")
        try:
            response = provider._service.users().messages().get(userId="me", id=message_id, format="raw").execute()
        except HttpError as error:
            if error.resp.status == 404:
                return None
            raise
        return _message(provider, response, message_id, raw=True)
    except LiveLookupError:
        raise
    except Exception as error:
        raise LiveLookupError("Gmail live lookup failed") from error


def _message_batch(provider, message_ids, *, raw=False, allow_not_found=False):
    responses = {}
    errors = set()
    failed = False
    pending = message_ids

    for attempt in range(3):
        current = {}
        seen = set()

        def callback(request_id, response, exception, *, pending=pending, seen=seen, current=current):
            nonlocal failed
            if request_id not in pending or request_id in seen:
                failed = True
                current.pop(request_id, None)
                return
            seen.add(request_id)
            errors.discard(request_id)
            if exception is not None:
                if not (allow_not_found and isinstance(exception, HttpError) and exception.resp.status == 404):
                    errors.add(request_id)
                current[request_id] = exception
            else:
                current[request_id] = response

        try:
            batch = provider._service.new_batch_http_request(callback=callback)
            for message_id in pending:
                batch.add(
                    provider._service.users()
                    .messages()
                    .get(
                        userId="me",
                        id=message_id,
                        format="raw" if raw else "minimal",
                        fields="id,threadId,labelIds,historyId" + (",raw" if raw else ""),
                    ),
                    request_id=message_id,
                )
            batch.execute()
        except Exception as error:
            failed = True
            # A batch-level 404 cannot confirm any individual message's absence.
            lookup_error = LiveLookupError("Gmail live lookup failed")
            lookup_error.__cause__ = error
            for message_id in pending:
                current.setdefault(message_id, lookup_error)
        for message_id in pending:
            responses.pop(message_id, None)
        responses.update(current)
        if failed or len(current) != len(pending):
            break
        pending = [
            message_id
            for message_id in pending
            if isinstance(current[message_id], HttpError) and current[message_id].resp.status in (429, 503)
        ]
        if not pending or attempt == 2:
            break
        time.sleep(2.0**attempt)
    return responses, failed or bool(errors) or len(responses) != len(message_ids)


def read_messages(provider, message_ids: list[str]) -> dict[str, LiveMessage | None | Exception]:
    """Read fresh content in bounded batches; only a member's 404 proves absence."""
    results = {message_id: LiveLookupError("Gmail live lookup failed") for message_id in message_ids}
    valid_ids = [message_id for message_id in results if isinstance(message_id, str) and message_id.strip()]
    for offset in range(0, len(valid_ids), LIVE_BATCH_SIZE):
        current_ids = valid_ids[offset : offset + LIVE_BATCH_SIZE]
        try:
            catalog = _catalog(provider)
        except Exception as error:
            for message_id in current_ids:
                results[message_id].__cause__ = error
            continue
        responses, _ = _message_batch(provider, current_ids, raw=True)
        for message_id in current_ids:
            response = responses.get(message_id)
            if isinstance(response, HttpError) and response.resp.status == 404:
                results[message_id] = None
                continue
            try:
                if isinstance(response, Exception):
                    raise response
                results[message_id] = _message(provider, response, message_id, catalog, raw=True)
            except LiveLookupError as error:
                results[message_id] = error
            except Exception as error:
                results[message_id].__cause__ = error
    return results


def list_messages(provider, *, incremental=False, sync_state=None, is_owned=None, on_progress=None) -> LiveSnapshot:
    """Read scoped Active mail and new capture candidates, or an exhaustive view."""
    result = LiveSnapshot(provider.source_name, provider.account)
    seen_ids = set()
    failed = False
    checked = 0

    def read_ids(message_ids, *, allow_not_found=False):
        nonlocal failed, checked
        for offset in range(0, len(message_ids), LIVE_BATCH_SIZE):
            current_ids = message_ids[offset : offset + LIVE_BATCH_SIZE]
            messages, batch_failed = _message_batch(provider, current_ids, allow_not_found=allow_not_found)
            failed |= batch_failed
            for message_id in current_ids:
                message = messages.get(message_id)
                if allow_not_found and isinstance(message, HttpError) and message.resp.status == 404:
                    continue
                try:
                    result.messages.append(_message(provider, message, message_id, catalog))
                except Exception:
                    failed = True
            checked += len(current_ids)
            if on_progress is not None:
                on_progress(checked)

    try:
        catalog = _catalog(provider)
        candidates = []
        queries = [{}]
        if incremental:
            candidates, new_state = provider.get_new_message_ids(sync_state)
            result = replace(result, sync_state=new_state)
            active_labels = {"INBOX", "DRAFT"} | {
                label_id
                for label_id, (_, kind) in catalog.items()
                if kind == "system" and label_id not in KNOWN_SYSTEM_LABELS
            }
            query = " ".join(f'-label:"{name}"' for name in sorted(provider._active_exclude_labels))
            queries = [
                {"labelIds": [label_id], **({"q": query} if query else {})}
                for label_id in sorted(active_labels)
                if catalog.get(label_id, (None, None))[0] not in provider._active_exclude_labels
            ]
        for filters in queries:
            token = None
            seen_tokens = set()
            query_ids = set()
            while True:
                response = (
                    provider._service.users()
                    .messages()
                    .list(userId="me", maxResults=500, pageToken=token, includeSpamTrash=True, **filters)
                    .execute()
                )
                if not isinstance(response, dict) or not isinstance(response.get("messages", []), list):
                    raise LiveLookupError("Gmail listing is malformed")
                message_ids = []
                for entry in response.get("messages", []):
                    if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not entry["id"]:
                        failed = True
                        continue
                    message_id = entry["id"]
                    if message_id in query_ids:
                        failed = True
                        continue
                    query_ids.add(message_id)
                    if message_id not in seen_ids:
                        seen_ids.add(message_id)
                        message_ids.append(message_id)
                read_ids(message_ids)
                token = response.get("nextPageToken")
                if token is None:
                    break
                if not isinstance(token, str) or not token or token in seen_tokens:
                    raise LiveLookupError("Gmail listing pagination is incomplete")
                seen_tokens.add(token)
        capture_ids = []
        for message_id in candidates:
            if not isinstance(message_id, str) or not message_id:
                failed = True
                continue
            if message_id in seen_ids:
                continue
            seen_ids.add(message_id)
            identity = LiveMessage(message_id, identity_token="gmail:" + message_id)
            if is_owned is None or not is_owned(identity):
                capture_ids.append(message_id)
        read_ids(capture_ids, allow_not_found=True)
        return replace(
            result, complete=not failed, reason="Some Gmail messages could not be checked" if failed else None
        )
    except LiveLookupError as error:
        return replace(result, reason=str(error))
    except Exception:
        return replace(result, reason="Gmail live enumeration failed")


def _history_id(response) -> str:
    history_id = response.get("historyId") if isinstance(response, dict) else None
    if not isinstance(history_id, str) or not history_id:
        raise LiveLookupError("Gmail history position is unavailable")
    return history_id


def _changes_inbox(record) -> bool:
    """Whether a history record puts mail into Inbox or takes it out."""
    return (
        any("INBOX" in item["message"].get("labelIds", []) for item in record.get("messagesAdded", []))
        # A deleted message without labels may have been in Inbox
        or any("INBOX" in item["message"].get("labelIds", ["INBOX"]) for item in record.get("messagesDeleted", []))
        or any(
            "INBOX" in item.get("labelIds", [])
            for key in ("labelsAdded", "labelsRemoved")
            for item in record.get(key, [])
        )
    )


def check_inbox(provider, position: str | None) -> tuple[bool, str]:
    """Ask Gmail's history for Inbox changes since a history ID; read no message.

    Without a usable position, the answer is that Inbox may have changed. The labelId
    parameter is not documented to report mail that leaves Inbox, so the changes to all
    mail are read and filtered here.
    """
    users = provider._service.users()
    latest = page_token = None
    while position is not None:
        try:
            response = (
                users.history()
                .list(
                    userId="me",
                    startHistoryId=position,
                    historyTypes=["messageAdded", "messageDeleted", "labelAdded", "labelRemoved"],
                    fields="historyId,nextPageToken,history(messagesAdded/message(id,labelIds),"
                    "messagesDeleted/message(id,labelIds),labelsAdded(message/id,labelIds),"
                    "labelsRemoved(message/id,labelIds))",
                    maxResults=500,
                    pageToken=page_token,
                )
                .execute()
            )
        except HttpError as error:
            if error.resp.status != 404:
                raise
            break  # Gmail no longer has the history since then
        # Changes made while the pages are read must be found by the next check
        latest = latest or _history_id(response)
        if any(_changes_inbox(record) for record in response.get("history", [])):
            return True, latest
        page_token = response.get("nextPageToken")
        if not page_token:
            return False, latest
    return True, _history_id(users.getProfile(userId="me", fields="historyId").execute())
