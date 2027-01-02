"""MCP tools driven through an in-process client session against synthetic archives."""

import asyncio
import hashlib
import json
import socket
import sqlite3
import subprocess
import sys

import pytest
from mcp import Client

from ownmail import cli, json_reads, mcp_server, read_json
from ownmail.active_cache import ActiveCache
from ownmail.archive import EmailArchive
from ownmail.mcp_passkeys import PasskeyStore
from ownmail.parser import EmailParser
from tests.test_active_search import mixed  # noqa: F401  (fixture)
from tests.test_read_json import run_read, store_message
from tests.test_search_readonly import run_json, substantive_files


def call(archive_dir, tool, arguments):
    async def session():
        async with Client(mcp_server.build_server(None, archive_dir)) as client:
            return await client.call_tool(tool, arguments)

    result = asyncio.run(session())
    assert len(result.content) == 1 and result.content[0].type == "text"
    return result.is_error, result.content[0].text


def store_dated(archive, identifier, date, iso_date, body, headers=""):
    raw = f"Subject: Report {identifier}\nDate: {date}\n{headers}\n{body}\n".encode()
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
        thread_inputs=parsed["thread_inputs"],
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
    store_dated(archive, "undated", "", None, "No date header")
    before = substantive_files(tmp_path)

    def ids(tool, arguments):
        is_error, text = call(archive.archive_dir, tool, arguments)
        assert is_error is False
        return [result["id"] for result in json.loads(text)["results"]]

    assert ids("search_messages", {"query": "budget"}) == ["older", "newer"]
    assert ids("list_recent", {"query": "budget"}) == ["newer", "older"]
    assert ids("list_recent", {}) == ["newer", "older", "undated"]
    assert ids("list_recent", {"query": "before:2025-01-01"}) == ["newer", "older"]
    is_error, text = call(archive.archive_dir, "list_recent", {"limit": 1, "offset": 1})
    assert is_error is False
    page = json.loads(text)
    assert [result["id"] for result in page["results"]] == ["older"]
    assert page["pagination"]["has_more"] is True
    is_error, text = call(archive.archive_dir, "list_recent", {"limit": 1, "offset": 2})
    page = json.loads(text)
    assert [(result["id"], result["date"]) for result in page["results"]] == [("undated", "")]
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
        ("search_messages", {"query": "in:sent"}, ["search", "--json", "--", "in:sent"], "invalid_query"),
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


def test_list_recent_puts_active_mail_first_without_writing_sidecars(mixed, tmp_path, monkeypatch):  # noqa: F811
    archive, ids = mixed
    monkeypatch.setattr(json_reads, "load_config", lambda *_: {})
    # Make the archive-only message the newest, so date order alone would list it first.
    with sqlite3.connect(archive.db.db_path) as conn:
        conn.execute("UPDATE emails SET email_date = '2025-01-01T00:00:00+00:00' WHERE email_id = ?", (ids["owned"],))
        conn.execute("UPDATE email_labels SET email_date = (SELECT email_date FROM emails WHERE rowid = email_rowid)")
    expected = [row[0] for row in archive.search("", sort="date_desc", limit=-1)]
    assert set(expected[:2]) == {ids["dual"], ids["live"]} and expected[2] == ids["owned"]
    before = substantive_files(tmp_path)
    assert any("/capture-" in name for name in before) and any("/entries/active-" in name for name in before)
    is_error, text = call(archive.archive_dir, "list_recent", {})
    assert is_error is False, text
    assert [result["id"] for result in json.loads(text)["results"]] == expected
    assert substantive_files(tmp_path) == before


def read_thread(archive_dir, **arguments):
    is_error, text = call(archive_dir, "read_thread", arguments)
    assert is_error is False, text
    page = json.loads(text)
    return [entry["id"] for entry in page["messages"]], page


def test_read_thread_pages_the_thread_oldest_first_as_read_message_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(json_reads, "load_config", lambda *_: {})
    archive = EmailArchive(tmp_path / "archive")
    # IDs sort against date order, and the undated reply sorts last despite its ID.
    store_dated(
        archive,
        "a-second",
        "Wed, 3 Jan 2024 10:00:00 +0000",
        "2024-01-03T10:00:00+00:00",
        "Second reply",
        "Message-ID: <second@example.test>\nReferences: <root@example.test> <first@example.test>\n",
    )
    store_dated(
        archive,
        "b-first",
        "Tue, 2 Jan 2024 10:00:00 +0000",
        "2024-01-02T10:00:00+00:00",
        "First reply",
        "Message-ID: <first@example.test>\nIn-Reply-To: <root@example.test>\n",
    )
    store_dated(
        archive,
        "c-root",
        "Mon, 1 Jan 2024 10:00:00 +0000",
        "2024-01-01T10:00:00+00:00",
        "Opening message",
        "Message-ID: <root@example.test>\n",
    )
    store_dated(archive, "d-undated", "", None, "Undated reply", "In-Reply-To: <second@example.test>\n")
    store_dated(
        archive,
        "e-alone",
        "Thu, 4 Jan 2024 10:00:00 +0000",
        "2024-01-04T10:00:00+00:00",
        "Unrelated",
        "Message-ID: <alone@example.test>\n",
    )
    archive.refresh_threads()
    before = substantive_files(tmp_path)

    thread = ["c-root", "b-first", "a-second", "d-undated"]
    ids, page = read_thread(archive.archive_dir, message_id="b-first")
    assert ids == thread
    for entry in page["messages"]:
        _, text = call(archive.archive_dir, "read_message", {"message_id": entry["id"], "body_limit": 5000})
        assert entry == json.loads(text)
    assert page["id"] == "b-first"
    assert page["pagination"] == {"limit": 20, "offset": 0, "has_more": False, "next_offset": None}

    ids, page = read_thread(archive.archive_dir, message_id="d-undated", limit=3, body_limit=4)
    assert ids == thread[:3] and page["pagination"]["next_offset"] == 3
    assert page["messages"][0]["body"] == "Open" and page["messages"][0]["truncated"] is True
    ids, page = read_thread(archive.archive_dir, message_id="d-undated", limit=3, offset=3)
    assert ids == thread[3:] and page["pagination"]["has_more"] is False

    ids, page = read_thread(archive.archive_dir, message_id="e-alone")
    assert ids == ["e-alone"] and page["pagination"]["has_more"] is False
    assert substantive_files(tmp_path) == before

    # One unreadable member reports an error in place; the rest of the page still reads.
    real_parse = read_json.EmailParser.parse_file

    def parse(*args, **kwargs):
        if b"Second reply" in kwargs["content"]:
            raise RuntimeError("synthetic parse failure")
        return real_parse(*args, **kwargs)

    monkeypatch.setattr(read_json.EmailParser, "parse_file", parse)
    (archive.archive_dir / "c-root.eml").unlink()
    ids, page = read_thread(archive.archive_dir, message_id="b-first")
    assert ids == thread
    errors = [entry.get("error", {}).get("code") for entry in page["messages"]]
    assert errors == ["unavailable", None, "parse_failed", None]
    assert page["messages"][1]["body"] == "First reply\n"


def test_read_thread_ends_a_page_at_its_character_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(json_reads, "load_config", lambda *_: {})
    monkeypatch.setattr(read_json, "MAX_THREAD_PAGE_LENGTH", 2000)
    archive = EmailArchive(tmp_path / "archive")
    extra = {"b": f"To: {'x' * 2500}@example.test\n"}
    for day, name in enumerate("abcde", 1):
        store_dated(
            archive,
            name,
            f"{day} Jan 2024 10:00:00 +0000",
            f"2024-01-0{day}T10:00:00+00:00",
            name * 700,
            f"Message-ID: <{name}@example.test>\nReferences: <a@example.test>\n{extra.get(name, '')}",
        )
    archive.refresh_threads()

    seen = []
    offset = 0
    while offset is not None:
        _, text = call(archive.archive_dir, "read_thread", {"message_id": "a", "limit": 4, "offset": offset})
        page = json.loads(text)
        assert sum(len(json.dumps(entry, ensure_ascii=False)) for entry in page["messages"]) <= 2000
        offset = page["pagination"]["next_offset"]
        assert page["pagination"]["has_more"] is (offset is not None)
        seen.append(([entry["id"] for entry in page["messages"]], page["size_limited"]))
        # The headers alone are over the limit, so no later page could hold this message either.
        assert all(("error" in entry) == (entry["id"] == "b") for entry in page["messages"])
    assert [name for names, _ in seen for name in names] == list("abcde")
    assert [limited for _, limited in seen] == [True] * (len(seen) - 1) + [False] and len(seen) > 1


def test_read_thread_merges_cached_copies_and_leaves_out_trash(mixed, tmp_path, monkeypatch):  # noqa: F811
    archive, ids = mixed
    monkeypatch.setattr(json_reads, "load_config", lambda *_: {})
    cache = archive.active_cache()
    cached_dual = next(entry["id"] for entry in cache.list_entries() if entry["provider_id"] == "dual")
    archive.refresh_threads()
    # The cached and archived copies of "dual" share a Message-ID; join the others to their thread.
    with sqlite3.connect(archive.db.db_path) as conn:
        rows = conn.execute("SELECT email_id, thread_id FROM thread_members").fetchall()
        assert {email_id for email_id, _ in rows} == {ids["dual"], cached_dual}
        thread_id = rows[0][1]
        conn.executemany(
            "INSERT INTO thread_members VALUES (?, ?)", [(ids["owned"], thread_id), (ids["live"], thread_id)]
        )
        conn.execute("UPDATE emails SET trashed_at = '2024-02-01T00:00:00' WHERE email_id = ?", (ids["owned"],))
    # Date order runs against ID order across the archive and Active indexes.
    older, newer = sorted([ids["dual"], ids["live"]], reverse=True)
    for email_id, date in ((older, "2023-12-01T00:00:00+00:00"), (newer, "2023-12-02T00:00:00+00:00")):
        db_path = cache.db.db_path if email_id.startswith("active-") else archive.db.db_path
        with sqlite3.connect(db_path) as conn:
            conn.execute("UPDATE emails SET email_date = ? WHERE email_id = ?", (date, email_id))
    before = substantive_files(tmp_path)

    for selected in (ids["live"], ids["dual"], cached_dual):
        found, page = read_thread(archive.archive_dir, message_id=selected)
        assert found == [older, newer]
    dual_entry = next(entry for entry in page["messages"] if entry["id"] == ids["dual"])
    assert dual_entry["archived"] is True and dual_entry["active"] is not None

    found, _ = read_thread(archive.archive_dir, message_id=ids["owned"])
    assert sorted(found) == sorted([ids["owned"], older, newer])
    assert substantive_files(tmp_path) == before

    def changed(*_args):
        raise ValueError("Active cache file changed while reading")

    monkeypatch.setattr(ActiveCache, "read", changed)
    _, page = read_thread(archive.archive_dir, message_id=ids["dual"])
    errors = {entry["id"]: entry.get("error", {}).get("code") for entry in page["messages"]}
    assert errors == {ids["dual"]: None, ids["live"]: "unavailable"}


@pytest.mark.parametrize(
    "arguments,code",
    [
        ({"message_id": "unknown-id"}, "not_found"),
        ({"message_id": ""}, "invalid_id"),
        ({"message_id": "x", "limit": 0}, "invalid_pagination"),
        ({"message_id": "x", "offset": -1}, "invalid_pagination"),
        ({"message_id": "x", "body_limit": 0}, "invalid_limit"),
    ],
)
def test_read_thread_errors_are_tool_errors(tmp_path, monkeypatch, arguments, code):
    archive, _, _ = store_message(tmp_path, b"Subject: Body\n\nReadable\n")
    monkeypatch.setattr(json_reads, "load_config", lambda *_: {})
    is_error, text = call(archive.archive_dir, "read_thread", arguments)
    assert is_error is True and json.loads(text)["error"]["code"] == code


def test_unavailable_archive_is_a_tool_error_and_creates_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(json_reads, "load_config", lambda *_: {})
    missing = tmp_path / "missing"
    is_error, text = call(missing, "list_recent", {})
    assert is_error is True and json.loads(text)["error"]["code"] == "unavailable"
    assert not missing.exists()


def run_mcp(monkeypatch, capsys, *options, global_options=()):
    monkeypatch.setattr(json_reads, "load_config", lambda *_: {})
    monkeypatch.setattr(sys, "argv", ["ownmail", *global_options, "mcp", *options])
    try:
        cli.main()
        status = 0
    except SystemExit as error:
        status = error.code
    captured = capsys.readouterr()
    return status, captured.err + captured.out


def lan_localhost(host, *_args, **_kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.10", 0))]


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.10", "::", "example.test", "lan-localhost"])
def test_serve_refuses_a_non_loopback_bind(monkeypatch, capsys, host):
    monkeypatch.setattr(mcp_server.MCPServer, "run", lambda *_a, **_k: pytest.fail("must not serve"))
    if host == "lan-localhost":
        monkeypatch.setattr(socket, "getaddrinfo", lan_localhost)
        host = "localhost"
    status, err = run_mcp(monkeypatch, capsys, "serve", "--host", host)
    assert status == 1
    assert "loopback-only" in err and "--public-url" in err


def serve_kwargs(monkeypatch, capsys, host, *options):
    calls = []
    monkeypatch.setattr(mcp_server.MCPServer, "run", lambda _self, *args, **kwargs: calls.append((args, kwargs)))
    status, err = run_mcp(monkeypatch, capsys, "serve", "--host", host, "--port", "9123", *options)
    assert status == 0 and len(calls) == 1 and calls[0][0] == ("streamable-http",)
    return err, calls[0][1]


@pytest.mark.parametrize("host,url", [("127.0.0.1", "127.0.0.1"), ("::1", "[::1]"), ("localhost", "localhost")])
def test_serve_runs_stateless_json_streamable_http_on_loopback(monkeypatch, capsys, host, url):
    err, kwargs = serve_kwargs(monkeypatch, capsys, host)
    assert f"http://{url}:9123/mcp" in err
    assert kwargs.pop("transport_security").enable_dns_rebinding_protection is True
    assert kwargs == {"host": host, "port": 9123, "stateless_http": True, "json_response": True}


def post_tools_list(app_kwargs, host_header):
    server = mcp_server.build_server(None, None)
    app = server.streamable_http_app(**app_kwargs)
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
    headers = [
        (b"host", host_header.encode()),
        (b"content-type", b"application/json"),
        (b"accept", b"application/json, text/event-stream"),
    ]
    scope = {"type": "http", "method": "POST", "path": "/mcp", "raw_path": b"/mcp", "query_string": b""}
    scope.update(root_path="", scheme="http", http_version="1.1", headers=headers, asgi={"version": "3.0"})
    sent = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        sent.append(message)

    async def request():
        async with server.session_manager.run():
            await app(scope, receive, send)

    asyncio.run(request())
    return next(message["status"] for message in sent if message["type"] == "http.response.start")


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.2", "::1", "0:0:0:0:0:0:0:1", "localhost"])
def test_served_app_rejects_a_foreign_host_header_for_every_loopback_spelling(monkeypatch, capsys, host):
    _, kwargs = serve_kwargs(monkeypatch, capsys, host)
    kwargs.pop("port")
    assert post_tools_list(kwargs, "evil.example:9123") == 421
    assert post_tools_list(kwargs, f"{mcp_server.url_host(host)}:9123") == 200


def test_serve_reports_a_bad_config_before_serving(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(mcp_server.MCPServer, "run", lambda *_a, **_k: pytest.fail("must not serve"))
    status, err = run_mcp(monkeypatch, capsys, "serve", global_options=("--config", str(tmp_path / "missing.yaml")))
    assert status == 1 and "Requested configuration file is unavailable" in err


def test_serve_warns_about_a_missing_archive_and_stops_quietly_on_ctrl_c(tmp_path, monkeypatch, capsys):
    def interrupted(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(mcp_server.MCPServer, "run", interrupted)
    status, err = run_mcp(monkeypatch, capsys, "serve", global_options=("--archive-root", str(tmp_path / "absent")))
    assert status == 0
    assert "absent is unavailable" in err and "Traceback" not in err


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
    code = "import sys, ownmail.cli; print(any(name.split('.')[0] in ('mcp', 'mcp_types', 'webauthn') for name in sys.modules))"
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout == "False\n"


def test_running_server_keeps_archive_and_passkey_store_on_the_same_config(tmp_path, monkeypatch):
    archive, identifier, _ = store_message(tmp_path, b"Subject: Original\n\nReadable\n")
    monkeypatch.setattr(json_reads, "load_config", lambda *_: {"archive_root": str(archive.archive_dir)})
    server = mcp_server.build_server(None, None)
    monkeypatch.setattr(json_reads, "load_config", lambda *_: {"db_dir": str(tmp_path / "other")})

    async def session():
        async with Client(server) as client:
            recent = await client.call_tool("list_recent", {})
            assert json.loads(recent.content[0].text)["results"][0]["id"] == identifier
            read = await client.call_tool("read_message", {"message_id": identifier})
            assert json.loads(read.content[0].text)["body"] == "Readable\n"

    asyncio.run(session())


def test_missing_webauthn_prints_install_hint():
    code = "import sys; sys.modules['webauthn'] = None; from ownmail.cli import main; main()"
    result = subprocess.run([sys.executable, "-c", code, "mcp", "serve"], capture_output=True, text=True)
    assert result.returncode == 1 and "pip install 'ownmail[mcp]'" in result.stderr


@pytest.mark.parametrize("command", [("passkey",), ("mcp", "passkey")])
def test_passkey_commands_need_no_extra(tmp_path, command):
    PasskeyStore(tmp_path, {}).issue("mail.example", "Phone")
    code = "import sys; sys.modules.update(dict.fromkeys(['mcp', 'webauthn', 'waitress'])); from ownmail.cli import main; main()"
    result = subprocess.run(
        [sys.executable, "-c", code, "--archive-root", str(tmp_path), *command, "list"], capture_output=True, text=True
    )
    assert (result.returncode, result.stderr) == (0, "") and result.stdout.startswith("ID\tHost")
