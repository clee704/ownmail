"""One search has a length limit and a time limit, and every reader is told which one it met."""

import asyncio
import itertools
import json
import sys
from types import SimpleNamespace

import pytest

from ownmail import cli, json_reads, search_limit
from ownmail.conversations import search_conversations
from ownmail.query import MAX_QUERY_LENGTH, MAX_QUERY_TERMS, parse_query
from ownmail.search_limit import SearchStopped, search_time_limit
from ownmail.search_readonly import open_search_archive
from tests import test_active_search
from tests.conftest import create_test_app

mixed = test_active_search.mixed

TOO_MANY_TERMS = " OR ".join(["word"] * (MAX_QUERY_TERMS + 1))
STOPPED = "The search was stopped because it took longer than 15 seconds."


@pytest.fixture
def archive(mixed):
    return mixed[0]


@pytest.fixture
def slow(archive, monkeypatch):
    """Return a function after which each SQLite instruction of a search seems to take a second."""
    archive.active_cache()

    def start():
        monkeypatch.setattr(search_limit, "time", SimpleNamespace(monotonic=itertools.count().__next__))
        monkeypatch.setattr(search_limit, "_CHECK_INTERVAL", 1)

    return start


def by_command(archive, query, monkeypatch, capsys):
    capsys.readouterr()
    cli.cmd_search(archive, query)
    return capsys.readouterr().out


def by_json_command(archive, query, monkeypatch, capsys):
    monkeypatch.setattr(json_reads, "load_config", lambda *_: {})
    monkeypatch.setattr(
        sys, "argv", ["ownmail", "--archive-root", str(archive.archive_dir), "search", "--json", "--", query]
    )
    capsys.readouterr()
    with pytest.raises(SystemExit) as exit_info:
        cli.main()
    assert exit_info.value.code == 1
    return json.loads(capsys.readouterr().out)["error"]["message"]


def by_mcp(archive, query, monkeypatch, capsys, public_host=None):
    mcp = pytest.importorskip("mcp")
    from ownmail import mcp_server

    monkeypatch.setattr(json_reads, "load_config", lambda *_: {})

    async def session():
        async with mcp.Client(mcp_server.build_server(None, archive.archive_dir, public_host)) as client:
            return await client.call_tool("search_messages", {"query": query})

    result = asyncio.run(session())
    assert result.is_error
    return json.loads(result.content[0].text)["error"]["message"]


def by_remote_mcp(archive, query, monkeypatch, capsys):
    return by_mcp(archive, query, monkeypatch, capsys, public_host="mail.example.com")


def by_message_list(archive, query, monkeypatch, capsys, conversations=False):
    client = create_test_app(archive, conversations=conversations).test_client()
    page = client.get("/search", query_string={"q": query}).get_data(as_text=True)
    assert "Try quoting phrases" not in page
    return page


def by_conversation_list(archive, query, monkeypatch, capsys):
    return by_message_list(archive, query, monkeypatch, capsys, conversations=True)


READERS = [by_command, by_json_command, by_mcp, by_remote_mcp, by_message_list, by_conversation_list]


@pytest.mark.parametrize("read", READERS)
def test_every_reader_says_why_a_long_search_is_refused(archive, monkeypatch, capsys, read):
    assert "The search has too many terms: 401, and the limit is 400" in read(
        archive, TOO_MANY_TERMS, monkeypatch, capsys
    )


@pytest.mark.parametrize("read", READERS)
def test_every_reader_says_that_a_slow_search_was_stopped(archive, slow, monkeypatch, capsys, read):
    slow()
    assert STOPPED in read(archive, "body", monkeypatch, capsys)


def test_limits_are_inclusive():
    assert not parse_query("x" * MAX_QUERY_LENGTH).has_error()
    assert "5,001 characters, and the limit is 5,000" in parse_query("x" * (MAX_QUERY_LENGTH + 1)).error
    # Operators and parentheses are not terms
    assert not parse_query("(" + " OR ".join(["word"] * MAX_QUERY_TERMS) + ")").has_error()
    for term in ('"a b"', "-word", "from:ana", "label:Work"):
        assert "401" in parse_query(" ".join([term] * (MAX_QUERY_TERMS + 1))).error


@pytest.mark.parametrize(
    "read",
    [
        lambda archive: archive.db.search("body"),
        lambda archive: archive.db.search("", limit=-1),
        lambda archive: archive.db.count_terms(["body"]),
        lambda archive: archive.active_cache().db.search("body"),
    ],
)
def test_each_read_of_a_search_can_be_stopped(archive, slow, read):
    slow()
    with pytest.raises(SearchStopped), search_time_limit():
        read(archive)


def test_statements_too_short_to_interrupt_share_the_limit(archive, slow, monkeypatch):
    slow()
    monkeypatch.setattr(search_limit, "_CHECK_INTERVAL", 1_000_000)
    with pytest.raises(SearchStopped), search_time_limit():
        for _ in range(100):
            archive.db.count_terms(["body"])


def test_the_limit_ends_with_the_search_on_a_shared_connection(archive, slow):
    count = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 5000) SELECT count(*) FROM n"
    with open_search_archive(archive.archive_dir, archive.config) as reader:
        assert reader.search("body")
        slow()
        assert reader.db._reader.execute(count).fetchone() == (5000,)
        with pytest.raises(SearchStopped):
            reader.search("body")
        assert reader.db._reader.execute(count).fetchone() == (5000,)


def test_index_maintenance_has_no_time_limit(archive, slow):
    slow()
    with search_time_limit():
        archive.active_cache().rebuild_index()
    assert len(archive.db.search("body")) == 2


def test_a_page_without_results_drops_a_suggestion_that_takes_too_long(archive, monkeypatch):
    client = create_test_app(archive).test_client()
    monkeypatch.setattr("ownmail.web.suggest_query", lambda archive, *_, **__: str(archive.db.count_terms(["body"])))
    assert "ownmail-suggestion" in client.get("/search?q=nosuchword").get_data(as_text=True)

    monkeypatch.setattr("ownmail.web.SEARCH_SECONDS", -1)
    response = client.get("/search?q=nosuchword")
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert "Search error" not in page
    assert "ownmail-suggestion" not in page


def test_opening_a_conversation_says_that_its_search_was_stopped(archive, slow):
    client = create_test_app(archive, conversations=True).test_client()
    [conversation, *_], _ = search_conversations(archive, "body", archive.active_infos(), limit=5, offset=0, sort="")
    url = f"/conversation/{conversation.messages[0].email_id}"
    slow()
    response = client.get(url, query_string={"return_to": "/search?q=body"})
    assert response.status_code == 503
    assert STOPPED in response.get_data(as_text=True)
