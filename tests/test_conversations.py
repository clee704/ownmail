"""Conversation grouping, matching and paging over real archive and Active indexes."""

import json
from dataclasses import replace
from zoneinfo import ZoneInfo

import pytest

from ownmail import roles
from ownmail.archive import EmailArchive
from ownmail.conversations import read_conversation, search_conversations
from ownmail.read_json import read_thread_json
from tests.test_live_sync import MailServer, cache_message, message, sync

NAMES = {"ana": "Ana Reyes", "ben": "Ben Okafor", "cho": "Cho Min", "dee": "Dee Hart"}


def mail(name, sender, subject, date, *, body="Body", parent=None, state="eligible", labels=(), account_roles=None):
    """A synthetic message; parent names the message it answers."""
    headers = [
        f"Subject: {subject}",
        f"Message-ID: <{name}@example.test>",
        f"From: {NAMES[sender]} <{sender}@example.test>",
        "To: reader@example.test",
    ]
    if date:
        headers.append(f"Date: {date} 12:00:00 +0000")
    if parent:
        headers.append(f"In-Reply-To: <{parent}@example.test>")
    raw = ("\n".join(headers) + f"\n\n{body} {name}").encode()
    return message(name, state=state, labels=labels, raw=raw, current_roles=account_roles)


# "harbor" spans owned and Active mail and carries its label, role and search
# words on different messages. "solo" and "news" are single messages.
MESSAGES = [
    mail("harbor1", "ana", "Harbor plan", "01 Jan 2024", labels=["Work"]),
    mail("solo", "dee", "Lunch", "02 Jan 2024", labels=["Work"]),
    mail("harbor2", "ben", "Re: Harbor plan", "03 Jan 2024", parent="harbor1", body="budget", labels=["SENT"]),
    mail("quay1", "ana", "Quay keys", "04 Jan 2024"),
    mail("harbor3", "ana", "Re: Harbor plan", "05 Jan 2024", parent="harbor2"),
    mail("quay2", "cho", "Re: Quay keys", "06 Jan 2024", parent="quay1", body="budget budget budget"),
    mail("news", "dee", "Newsletter", "07 Jan 2024"),
]


def archive_of(root, messages):
    archive = EmailArchive(
        root / "archive",
        {
            "sources": [
                {"name": "mail", "type": "gmail_api", "account": "reader@example.test", "active_downloads": True}
            ]
        },
    )
    server = MailServer(messages)
    sync(archive, server)
    archive.refresh_threads()
    return archive, server


@pytest.fixture
def archived(tmp_path):
    return archive_of(tmp_path, MESSAGES)[0]


@pytest.fixture
def mixed(tmp_path):
    """The same mail with harbor3 still on the server, unread by any capture."""
    active = [
        replace(m, state="active", roles=frozenset({roles.INBOX}), labels=("INBOX",))
        if m.message_id == "harbor3"
        else m
        for m in MESSAGES
    ]
    return archive_of(tmp_path, active)[0]


def names(archive, email_ids):
    """Map stored IDs back to the synthetic message names."""
    found = {}
    for email_id in email_ids:
        row = archive.get_readable_email(email_id)
        raw = (archive.archive_dir / row[1]).read_text()
        found[email_id] = raw.split("Message-ID: <")[1].split("@")[0]
    return found


def listing(archive, query="", *, limit=50, offset=0, sort="date_desc"):
    """Return (all message names, matching names) per listed conversation, and the total."""
    page, total = search_conversations(
        archive, query, archive.active_infos(), limit=limit, offset=offset, sort=sort, tz=ZoneInfo("UTC")
    )
    rows = []
    for conversation in page:
        name = names(archive, [m.email_id for m in conversation.messages])
        rows.append((list(name.values()), [name[m.email_id] for m in conversation.matching]))
    return rows, total


HARBOR = ["harbor1", "harbor2", "harbor3"]
QUAY = ["quay1", "quay2"]


def test_list_shows_one_row_per_conversation_ordered_by_newest_message(archived):
    assert listing(archived) == (
        [(["news"], ["news"]), (QUAY, QUAY), (HARBOR, HARBOR), (["solo"], ["solo"])],
        4,
    )
    ascending, _ = listing(archived, sort="date_asc")
    assert ascending == listing(archived)[0][::-1]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("from:ben@example.test", [(HARBOR, ["harbor2"])]),
        ("label:Work", [(["solo"], ["solo"]), (HARBOR, ["harbor1"])]),
        ("role:sent", [(HARBOR, ["harbor2"])]),
        ("budget", [(QUAY, ["quay2"]), (HARBOR, ["harbor2"])]),
        ("before:2024-01-02", [(HARBOR, ["harbor1"])]),
        ("-label:Work before:2024-01-05", [(QUAY, ["quay1"]), (HARBOR, ["harbor2"])]),
        ("nosuchword", []),
    ],
)
def test_any_matching_message_lists_the_whole_conversation(archived, query, expected):
    assert listing(archived, query) == (expected, len(expected))


def test_position_follows_the_newest_match_instead_of_the_newest_message(archived):
    """harbor3 is newer than quay1, but only quay1 and harbor1 match."""
    rows, _ = listing(archived, "from:ana@example.test before:2024-01-05")
    assert [matching for _, matching in rows] == [["quay1"], ["harbor1"]]


def test_relevance_uses_the_best_match_of_each_conversation(archived):
    rows, _ = listing(archived, "budget OR plan", sort="relevance")
    ranked = [row[0] for row in archived.search("budget OR plan", sort="relevance")]
    best = names(archived, ranked[:1])[ranked[0]]
    assert best in rows[0][1]
    assert len(rows) == 2


def test_case_variants_of_a_label_do_not_repeat_a_message(tmp_path):
    archive, _ = archive_of(tmp_path, [mail("one", "ana", "Labels", "01 Jan 2024", labels=["Work", "WORK"])])
    assert listing(archive, "label:work") == ([(["one"], ["one"])], 1)


def test_active_and_archived_mail_share_a_row_that_lists_first(mixed):
    rows, total = listing(mixed)
    assert rows[0] == (HARBOR, HARBOR)
    assert total == 4
    assert listing(mixed, "is:active") == ([(HARBOR, ["harbor3"])], 1)
    assert (HARBOR, ["harbor1", "harbor2"]) in listing(mixed, "is:archived")[0]


def test_a_cached_copy_of_an_archived_message_counts_once(tmp_path):
    archive, server = archive_of(tmp_path, MESSAGES)
    owned = {
        m.email_id
        for c in search_conversations(archive, "", {}, limit=50, offset=0, sort="date_desc")[0]
        for m in c.messages
    }
    copy = next(m for m in MESSAGES if m.message_id == "harbor2")
    cache_message(archive, server, replace(copy, state="active", labels=("INBOX", "OnServer")))
    archive.refresh_threads()
    rows, _ = listing(archive)
    assert rows[0] == (HARBOR, HARBOR)
    # Only the cached copy carries the label, and the archived one stands for it.
    page, _ = search_conversations(
        archive, "label:OnServer", archive.active_infos(), limit=5, offset=0, sort="date_desc"
    )
    assert [m.email_id in owned for m in page[0].messages] == [True] * 3
    assert listing(archive, "label:OnServer") == ([(HARBOR, ["harbor2"])], 1)


def test_unavailable_cached_file_leaves_its_conversation(mixed):
    cache = mixed.active_cache()
    entry = cache.list_entries()[0]
    cache.path(entry["id"]).unlink()
    assert (["harbor1", "harbor2"], ["harbor1", "harbor2"]) in listing(mixed)[0]


def test_trashed_messages_leave_the_conversation(archived):
    page, _ = search_conversations(archived, "", {}, limit=50, offset=0, sort="date_desc")
    harbor = next(c for c in page if len(c.messages) == 3)
    assert archived.trash_email(harbor.messages[2].email_id)
    assert (["harbor1", "harbor2"], ["harbor1", "harbor2"]) in listing(archived)[0]


@pytest.mark.parametrize("sort", ["date_desc", "date_asc", "relevance"])
@pytest.mark.parametrize("query", ["", "Body"])
@pytest.mark.parametrize("same_date", [False, True])
def test_paging_neither_repeats_nor_skips_conversations(tmp_path, sort, query, same_date):
    """Ties are broken by message ID, so equal dates page as stably as distinct ones."""
    messages = []
    for number in range(9):
        date = "01 Jan 2024" if same_date else f"{number + 1:02} Jan 2024"
        messages.append(mail(f"t{number}a", "ana", f"Topic {number}", date))
        if number % 3:
            state = "active" if number % 3 == 1 else "eligible"
            messages.append(mail(f"t{number}b", "ben", f"Re: Topic {number}", date, parent=f"t{number}a", state=state))
    archive, _ = archive_of(tmp_path, messages)
    whole, total = listing(archive, query, sort=sort)
    assert total == len(whole) == len({tuple(row[0]) for row in whole})
    paged = [row for page in range(5) for row in listing(archive, query, limit=2, offset=page * 2, sort=sort)[0]]
    assert paged == whole
    assert total == 9


@pytest.mark.parametrize("sort", ["date_desc", "date_asc"])
def test_equal_dates_order_by_message_id_without_an_active_cache(tmp_path, sort):
    folder = tmp_path / "archive" / "sources" / "mail"
    folder.mkdir(parents=True)
    for number in range(12):
        (folder / f"{number}.eml").write_bytes(mail(f"t{number}", "ana", "Topic", "01 Jan 2024").raw)
    archive = EmailArchive(tmp_path / "archive", {})
    archive.scan_archive("reader@example.test")
    assert archive.active_cache() is None
    page, total = search_conversations(archive, "", archive.active_infos(), limit=50, offset=0, sort=sort)
    listed = [conversation.messages[0].email_id for conversation in page]
    assert total == 12
    assert listed == sorted(listed, reverse=sort == "date_desc")


@pytest.mark.parametrize("fixture", ["archived", "mixed"])
def test_expanded_messages_agree_with_the_thread_the_json_reader_returns(request, fixture):
    archive = request.getfixturevalue(fixture)
    infos = archive.active_infos()
    page, _ = search_conversations(archive, "budget", infos, limit=50, offset=0, sort="date_desc")
    for listed in page:
        opened = read_conversation(archive, listed.messages[0].email_id, "budget", infos)
        assert opened == listed
        thread = json.loads(read_thread_json(archive, listed.messages[0].email_id, limit=50, offset=0, body_limit=10))
        assert [m.email_id for m in opened.messages] == [m["id"] for m in thread["messages"]]


def undate(archive, *subjects):
    with archive.db._connect() as conn:
        for subject in subjects:
            conn.execute("UPDATE emails SET email_date = NULL WHERE subject = ?", (subject,))


@pytest.mark.parametrize("sort", ["date_desc", "date_asc"])
def test_undated_conversations_follow_dated_ones(archived, sort):
    undate(archived, "Newsletter")
    order = [["solo"], HARBOR, QUAY] if sort == "date_asc" else [QUAY, HARBOR, ["solo"]]
    assert [listed for listed, _ in listing(archived, sort=sort)[0]] == [*order, ["news"]]
    paged = [listing(archived, sort=sort, limit=1, offset=offset)[0][0][0] for offset in range(4)]
    assert paged == [*order, ["news"]]


def test_undated_match_ends_its_conversation_which_keeps_its_dated_place(archived):
    undate(archived, "Quay keys")
    page, _ = search_conversations(archived, "subject:quay", {}, limit=5, offset=0, sort="date_desc")
    assert listing(archived, "subject:quay") == ([(["quay2", "quay1"], ["quay2", "quay1"])], 1)
    assert page[0].newest_match.subject == "Re: Quay keys"
    # The date of its other message, not the missing one, places it before the older conversations.
    assert [listed[0] for listed, _ in listing(archived)[0]] == ["news", "quay2", "harbor1", "solo"]
