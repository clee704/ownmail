"""MCP tools driven through an in-process client session against synthetic archives."""

import asyncio
import hashlib
import json
import subprocess
import sys

import pytest
from mcp import Client

from ownmail import cli, json_reads, mcp_server
from ownmail.archive import EmailArchive
from ownmail.parser import EmailParser
from tests.test_read_json import run_read, store_message
from tests.test_search_readonly import run_json, substantive_files


def call(archive_dir, tool, arguments):
    async def session():
        async with Client(mcp_server.build_server(None, archive_dir)) as client:
            return await client.call_tool(tool, arguments)

    result = asyncio.run(session())
    assert len(result.content) == 1 and result.content[0].type == "text"
    return result.is_error, result.content[0].text


def store_dated(archive, identifier, date, iso_date, body):
    raw = f"Subject: Report {identifier}\nDate: {date}\n\n{body}\n".encode()
    path = archive.archive_dir / f"{identifier}.eml"
    path.write_bytes(raw)
    parsed = EmailParser.parse_file(content=raw)
    archive.db.mark_downloaded(identifier, identifier, path.name, hashlib.sha256(raw).hexdigest(), email_date=iso_date)
    archive.db.index_email(
        identifier,
        parsed["subject"],
        parsed["sender"],
        parsed["recipients"],
        parsed["date_str"],
        parsed["body"],
        parsed["attachments"],
    )


def test_tools_return_the_cli_json_documents_without_writing(tmp_path, monkeypatch, capsys):
    archive, identifier, _ = store_message(tmp_path, b"Subject: Quarterly invoice\n\nReadable body\n")
    capsys.readouterr()
    before = substantive_files(tmp_path)
    _, cli_search, _ = run_json(monkeypatch, capsys, archive.archive_dir, "invoice", "--limit", "5")
    is_error, text = call(archive.archive_dir, "search_messages", {"query": "invoice", "limit": 5})
    assert is_error is False and json.loads(text) == cli_search
    assert cli_search["results"][0]["id"] == identifier

    _, cli_read, _ = run_read(monkeypatch, capsys, archive.archive_dir, identifier, "--body-limit", "8")
    is_error, text = call(archive.archive_dir, "read_message", {"message_id": identifier, "body_limit": 8})
    assert is_error is False and json.loads(text) == cli_read
    assert cli_read["body"] == "Readable" and cli_read["truncated"] is True
    assert substantive_files(tmp_path) == before


def test_list_recent_is_newest_first_where_search_ranks_by_relevance(tmp_path, monkeypatch):
    monkeypatch.setattr(json_reads, "load_config", lambda *_: {})
    archive = EmailArchive(tmp_path / "archive")
    store_dated(archive, "older", "Mon, 1 Jan 2024 10:00:00 +0000", "2024-01-01T10:00:00", "budget " * 40)
    store_dated(
        archive,
        "newer",
        "Sat, 1 Jun 2024 10:00:00 +0000",
        "2024-06-01T10:00:00",
        "budget mentioned once among many other words",
    )
    before = substantive_files(tmp_path)

    def ids(tool, arguments):
        is_error, text = call(archive.archive_dir, tool, arguments)
        assert is_error is False
        return [result["id"] for result in json.loads(text)["results"]]

    assert ids("search_messages", {"query": "budget"}) == ["older", "newer"]
    assert ids("list_recent", {"query": "budget"}) == ["newer", "older"]
    assert ids("list_recent", {}) == ["newer", "older"]
    is_error, text = call(archive.archive_dir, "list_recent", {"limit": 1, "offset": 1})
    assert is_error is False
    page = json.loads(text)
    assert [result["id"] for result in page["results"]] == ["older"]
    assert page["pagination"]["has_more"] is False
    assert substantive_files(tmp_path) == before


@pytest.mark.parametrize(
    "tool,arguments,cli_args,code",
    [
        (
            "search_messages",
            {"query": "x", "limit": 0},
            ["search", "--json", "--limit", "0", "--", "x"],
            "invalid_pagination",
        ),
        ("list_recent", {"offset": -1}, ["search", "--json", "--offset", "-1", "--", ""], "invalid_pagination"),
        ("search_messages", {"query": "from:"}, ["search", "--json", "--", "from:"], "invalid_query"),
        ("read_message", {"message_id": "unknown-id"}, ["read", "unknown-id"], "not_found"),
        ("read_message", {"message_id": ""}, ["read", ""], "invalid_id"),
        ("read_message", {"message_id": "x", "body_limit": 0}, ["read", "x", "--body-limit", "0"], "invalid_limit"),
    ],
)
def test_error_envelopes_match_the_cli_and_are_tool_errors(
    tmp_path, monkeypatch, capsys, tool, arguments, cli_args, code
):
    archive, _, _ = store_message(tmp_path, b"Subject: Body\n\nReadable\n")
    monkeypatch.setattr(json_reads, "load_config", lambda *_: {})
    monkeypatch.setattr(sys, "argv", ["ownmail", "--archive-root", str(archive.archive_dir), *cli_args])
    capsys.readouterr()
    before = substantive_files(tmp_path)
    with pytest.raises(SystemExit) as exit_info:
        cli.main()
    assert exit_info.value.code == 1
    cli_document = json.loads(capsys.readouterr().out)
    is_error, text = call(archive.archive_dir, tool, arguments)
    assert is_error is True
    assert json.loads(text) == cli_document and cli_document["error"]["code"] == code
    assert substantive_files(tmp_path) == before


def test_unavailable_archive_is_a_tool_error_and_creates_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(json_reads, "load_config", lambda *_: {})
    missing = tmp_path / "missing"
    is_error, text = call(missing, "list_recent", {})
    assert is_error is True and json.loads(text)["error"]["code"] == "unavailable"
    assert not missing.exists()


def run_mcp(monkeypatch, capsys, *options):
    monkeypatch.setattr(sys, "argv", ["ownmail", "mcp", *options])
    try:
        cli.main()
        status = 0
    except SystemExit as error:
        status = error.code
    captured = capsys.readouterr()
    return status, captured.err + captured.out


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.10", "::", "example.test"])
def test_serve_refuses_a_non_loopback_bind(monkeypatch, capsys, host):
    monkeypatch.setattr(mcp_server.MCPServer, "run", lambda *_a, **_k: pytest.fail("must not serve"))
    status, err = run_mcp(monkeypatch, capsys, "serve", "--host", host)
    assert status == 1
    assert "loopback-only" in err and "TASK-159.3" in err


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
def test_serve_runs_stateless_json_streamable_http_on_loopback(monkeypatch, capsys, host):
    calls = []
    monkeypatch.setattr(mcp_server.MCPServer, "run", lambda _self, *args, **kwargs: calls.append((args, kwargs)))
    status, err = run_mcp(monkeypatch, capsys, "serve", "--host", host, "--port", "9123")
    assert status == 0 and f"{host}:9123/mcp" in err
    assert calls == [
        (("streamable-http",), {"host": host, "port": 9123, "stateless_http": True, "json_response": True})
    ]


@pytest.mark.parametrize("options", [("serve",), ("serve", "--host", "0.0.0.0"), ()])
def test_missing_extra_prints_install_hint(monkeypatch, capsys, options):
    monkeypatch.setattr(mcp_server.MCPServer, "run", lambda *_a, **_k: pytest.fail("must not serve"))
    for name in [name for name in sys.modules if name.partition(".")[0] in ("mcp", "mcp_types")]:
        monkeypatch.setitem(sys.modules, name, None)
    monkeypatch.delitem(sys.modules, "ownmail.mcp_server")
    monkeypatch.delattr("ownmail.mcp_server")
    status, err = run_mcp(monkeypatch, capsys, *options)
    assert status == 1
    assert "pip install 'ownmail[mcp]'" in err


def test_mcp_without_subcommand_prints_help(monkeypatch, capsys):
    status, output = run_mcp(monkeypatch, capsys)
    assert status == 1 and "usage: ownmail mcp" in output


def test_base_cli_does_not_import_the_sdk():
    code = "import sys, ownmail.cli; print(any(name.split('.')[0] in ('mcp', 'mcp_types') for name in sys.modules))"
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout == "False\n"
