"""label: ignores case, so a message with the labels Topic and TOPIC is still one result."""

import json

import pytest
from lxml import html

from ownmail import cli
from ownmail.archive import EmailArchive
from tests.conftest import create_test_app
from tests.test_mcp_server import call, store_dated
from tests.test_search_readonly import run_json

LABELS = {
    "m1": ["Topic", "TOPIC"],
    "m2": ["Topic"],
    "m3": ["Topic", "TOPIC", "topic"],
    "m4": ["TOPIC", "Other"],
    "m5": ["Topic", "TOPIC"],
}
IDS = sorted(LABELS)


@pytest.fixture
def archive(tmp_path):
    archive = EmailArchive(tmp_path / "archive", {})
    for day, (identifier, labels) in enumerate([*LABELS.items(), ("trashed", ["Topic", "TOPIC"])], 1):
        date = f"2026-01-{day:02d}T12:00:00+00:00"
        store_dated(archive, identifier, f"{day} Jan 2026 12:00:00 +0000", date, "Synthetic body")
        archive.db.set_labels_for_email(identifier, labels)
    archive.db.trash_email("trashed", "trash/trashed.eml")
    return archive


@pytest.mark.parametrize("query", ["label:topic", "body label:topic", "label:Topic label:TOPIC"])
@pytest.mark.parametrize("sort", ["relevance", "date_desc", "date_asc"])
def test_pages_hold_each_message_once(archive, query, sort):
    pages = [[row[0] for row in archive.search(query, limit=2, offset=offset, sort=sort)] for offset in (0, 2, 4)]
    assert [len(page) for page in pages] == [2, 2, 1]
    assert sorted(sum(pages, [])) == IDS
    if sort != "relevance":
        assert sum(pages, []) == sorted(IDS, reverse=sort == "date_desc")


def test_command_json_and_mcp_return_each_message_once(archive, monkeypatch, capsys):
    capsys.readouterr()
    cli.cmd_search(archive, "label:topic")
    output = capsys.readouterr().out
    assert "Found 5 results" in output
    assert [output.count(f"Subject: Report {identifier}\n") for identifier in IDS] == [1] * 5

    _, first, _ = run_json(monkeypatch, capsys, archive.archive_dir, "label:topic", "--limit", "3")
    options = ("--limit", "3", "--offset", "3")
    _, second, _ = run_json(monkeypatch, capsys, archive.archive_dir, "label:topic", *options)
    assert [len(page["results"]) for page in (first, second)] == [3, 2]
    assert [page["pagination"]["has_more"] for page in (first, second)] == [True, False]
    assert sorted(row["id"] for page in (first, second) for row in page["results"]) == IDS

    is_error, text = call(archive.archive_dir, "search_messages", {"query": "label:topic", "limit": 3})
    assert not is_error and json.loads(text) == first


@pytest.mark.parametrize("conversations", [False, True])
def test_web_pages_and_sidebar_counts_match_the_results(archive, conversations):
    client = create_test_app(archive, conversations=conversations, page_size=3).test_client()

    def page_of(path):
        page = html.fromstring(client.get(path).data)
        return page, page.xpath('//ul[@id="ownmail-email-list"]/li')

    page, first = page_of("/search?q=label:topic&sort=date_desc")
    _, second = page_of("/search?q=label:topic&sort=date_desc&page=2")
    assert [len(first), len(second)] == [3, 2]
    entries = page.xpath('//ul[contains(@class, "ownmail-sidebar-labels")]/li/a')
    assert {entry.get("title") for entry in entries} == {"Topic — 5", "TOPIC — 5", "topic — 5", "Other — 1"}


def test_counts_leave_out_trash_and_fold_only_ascii_like_search(archive):
    archive.db.set_labels_for_email("trashed", ["Topic", "ToPiC"])
    archive.db.set_labels_for_email("m2", ["École"])
    archive.db.set_labels_for_email("m4", ["école"])
    counts = archive.db.get_label_counts()
    assert counts == {"Topic": 3, "TOPIC": 3, "topic": 3, "École": 1, "école": 1}
    for label, count in counts.items():
        assert len(archive.search(f"label:{label}")) == count
