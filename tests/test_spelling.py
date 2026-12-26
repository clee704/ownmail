"""A search that finds nothing offers the reader a spelling that the archive contains."""

from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from lxml import html

from ownmail.archive import EmailArchive
from tests.conftest import create_test_app
from tests.test_live_sync import MailServer, cache_message, message, sync

ACCOUNT = "me@example.com"

BODIES = [
    "Your mortgage payment is due.",
    "The mortgage statement for March.",
    "Notes about portage.",
    "Send money today.",
    "This and that.",
    "All the money is here.",
    "The monkey escaped.",
    "The receipt for your flight.",
    "Lunch on monday at the café.",
    "서울에서 회의합니다",
    "Order AB12345 has shipped.",
]


def add(archive, root, body, *, subject="Note", sender="Alice Example <alice@example.com>"):
    source = Path(root) / "new.eml"
    source.write_text(
        f"From: {sender}\nTo: {ACCOUNT}\nSubject: {subject}\nDate: Mon, 14 Sep 2026 10:00:00 +0000\n"
        f"Content-Type: text/plain; charset=utf-8\n\n{body}\n",
        encoding="utf-8",
    )
    assert archive.import_email(source, account=ACCOUNT) == "imported"


@pytest.fixture
def archive(tmp_path):
    archive = EmailArchive(tmp_path / "archive", {})
    for body in BODIES:
        add(archive, tmp_path, body)
    return archive


def offered(archive, query, conversations=True, **params):
    """Return the query behind the suggestion link, or None if the page has no suggestion."""
    with create_test_app(archive, conversations=conversations).test_client() as client:
        response = client.get("/search", query_string={"q": query, **params})
    assert response.status_code == 200
    links = html.fromstring(response.get_data(as_text=True)).xpath('//p[@class="ownmail-suggestion"]/a')
    if not links:
        return None
    [target] = parse_qs(urlsplit(links[0].get("href")).query)["q"]
    assert links[0].text_content() == target
    return target


@pytest.mark.parametrize("conversations", [True, False])
def test_the_suggested_search_runs_only_from_its_link(archive, conversations):
    with create_test_app(archive, conversations=conversations).test_client() as client:
        page = html.fromstring(client.get("/search?q=mortage&sort=date_asc").get_data(as_text=True))
        assert 'No results found for "mortage"' in page.text_content()
        assert not page.find_class("ownmail-email-row")
        [link] = page.xpath('//p[@class="ownmail-suggestion"]/a')
        assert link.get("href") == "/search?q=mortgage&sort=date_asc"
        assert "mortgage payment" in client.get(link.get("href")).get_data(as_text=True)


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        pytest.param("reciept", "receipt", id="swapped letters"),
        pytest.param("MORTAGE", "mortgage", id="capitals"),
        pytest.param("mortage payment", "mortgage payment", id="one word of several"),
        pytest.param("mortage, payment", "mortgage, payment", id="punctuation"),
        pytest.param("from:alcie money", "from:alice money", id="filter"),
        pytest.param("subject:ntoe before:2027-01-01", "subject:note before:2027-01-01", id="column"),
        pytest.param('"mortage payment" -flight', '"mortgage payment" -flight', id="phrase"),
        pytest.param('from:"alice exmple"', 'from:"alice example"', id="phrase in a filter"),
        pytest.param(
            '-wwwww -xxxxx -"yyyyy" -zzzzz mortage', '-wwwww -xxxxx -"yyyyy" -zzzzz mortgage', id="excluded words"
        ),
        pytest.param("(mortage OR zzzzzz)", "(mortgage OR zzzzzz)", id="group"),
        pytest.param("caffé", "cafe", id="accent"),
    ],
)
def test_one_misspelled_word_is_corrected(archive, query, expected):
    assert offered(archive, query) == expected


@pytest.mark.parametrize(
    "query",
    [
        pytest.param("mortgage", id="has results"),
        pytest.param("zzzzzz", id="nothing similar"),
        pytest.param("monday flight", id="known words that share no message"),
        pytest.param("monkey today", id="known word near another"),
        pytest.param("mortage flight", id="corrected search finds nothing"),
        pytest.param("mortage reciept", id="two misspelled words"),
        pytest.param("before:2020-01-01 mortage", id="no message in the dates"),
        pytest.param('flight -mortage -"reciept"', id="has results without the excluded words"),
        pytest.param("subject:mortage", id="similar word only in another column"),
        pytest.param("mony*", id="prefix"),
        pytest.param("alcie@example.com", id="address"),
        pytest.param("AB112345", id="code"),
        pytest.param("fro", id="short word"),
        pytest.param("andd", id="operator"),
        pytest.param("회위", id="Korean"),
        pytest.param("", id="empty"),
    ],
)
def test_no_suggestion(archive, query):
    assert offered(archive, query) is None


def test_the_more_frequent_word_wins(archive):
    assert offered(archive, "monney") == "money"


def test_a_stem_is_never_offered(archive):
    """The index holds mortgag, one letter from mortag. Mail holds only mortgage."""
    assert offered(archive, "mortag") == "mortgage"


def test_a_word_form_missing_from_mail_becomes_one_that_occurs(archive):
    assert offered(archive, "mortages") == "mortgage"


def test_a_distant_word_with_the_same_stem_is_not_offered(archive, tmp_path):
    """universe and university share a stem."""
    add(archive, tmp_path, "The university.")
    assert offered(archive, "univrse") is None


def test_a_misspelling_left_only_in_trash_is_corrected(archive, tmp_path):
    add(archive, tmp_path, "A mortage in the trash.")
    [row] = archive.search("mortage")
    archive.db.trash_email(row[0], "trash/new.eml")
    assert offered(archive, "mortage") == "mortgage"


def test_words_only_in_trash_are_not_offered(archive):
    for row in archive.search("mortgage"):
        archive.db.trash_email(row[0], "trash/new.eml")
    assert offered(archive, "mortage") == "portage"


def test_a_missing_message_file_gives_no_suggestion(archive):
    [row] = archive.search("receipt")
    (archive.archive_dir / row[1]).unlink()
    assert offered(archive, "reciept") is None


def test_a_label_is_not_corrected(archive):
    [row] = archive.search("money today")
    archive.db.set_labels_for_email(row[0], ["money"])
    assert offered(archive, "label:mony") is None


def test_a_misspelling_in_another_column_does_not_hide_the_suggestion(archive, tmp_path):
    add(archive, tmp_path, "Here is your reciept.", subject="Receipt")
    assert offered(archive, "subject:reciept") == "subject:receipt"


def test_a_page_past_the_last_result_gets_no_suggestion(archive):
    assert offered(archive, "mortage", page=2) is None


def test_a_parse_error_is_the_only_message(archive):
    assert offered(archive, "(mortage") is None


def test_the_query_is_escaped(archive):
    query = 'mortage OR "<b>&sort=x"'
    corrected = 'mortgage OR "<b>&sort=x"'
    assert offered(archive, query) == corrected
    with create_test_app(archive).test_client() as client:
        assert "<b>&" not in client.get("/search", query_string={"q": query}).get_data(as_text=True)


@pytest.mark.parametrize("conversations", [True, False])
def test_a_word_only_in_active_mail_is_offered(archive, conversations):
    raw = b"Subject: Plumbing\nFrom: sender@example.com\nDate: Mon, 14 Sep 2026 10:00:00 +0000\n\nThe faucet leaks."
    active = message(raw=raw)
    cache_message(archive, MailServer([active]), active)
    assert offered(archive, "fauset is:active", conversations) == "faucet is:active"
    assert offered(archive, "fauset is:archived", conversations) is None


def test_archived_mail_with_a_cached_copy_counts_as_active(tmp_path):
    source = {"name": "mail", "type": "gmail_api", "account": "reader@example.test", "active_downloads": True}
    archive = EmailArchive(tmp_path / "archive", {"sources": [source]})
    raw = b"Subject: Plumbing\nFrom: a@example.com\nDate: Mon, 14 Sep 2026 10:00:00 +0000\n\nThe faucet leaks."
    owned = message(raw=raw, state="eligible")
    server = MailServer([owned])
    sync(archive, server)
    cache_message(archive, server, replace(owned, state="active"))
    assert offered(archive, "fauset is:active") == "faucet is:active"
    assert offered(archive, "fauset -is:active") is None
