"""Connect OAuth clients to the public MCP server with a disposable passkey."""

import asyncio
import io
import json
import os
import re
import sqlite3
import sys
import threading
import time
from base64 import urlsafe_b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from html import unescape
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

import httpx2
import pytest
from mcp.client.auth.oauth2 import OAuthClientProvider
from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata
from starlette.testclient import TestClient

from ownmail import cli, json_reads, mcp_oauth, mcp_passkeys, mcp_server
from ownmail.config import mcp_redirect_hosts
from ownmail.mcp_passkeys import PasskeyStore, StoreUnavailable
from ownmail.mcp_state import SignedState
from tests import test_mcp_passkeys
from tests.test_mcp_passkeys import COOKIE, HOST, ORIGIN, Authenticator, begin, finish
from tests.test_mcp_server import run_mcp
from tests.test_read_json import store_message

issue_link = test_mcp_passkeys.issue_link

RESOURCE = f"{ORIGIN}/mcp"
CALLBACK = "https://client.example/callback"
VERIFIER = "v" * 43
CHALLENGE = urlsafe_b64encode(sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
RPC_HEADERS = {"Accept": "application/json, text/event-stream"}


@pytest.fixture
def public_server(tmp_path, monkeypatch):
    monkeypatch.setattr(json_reads, "load_config", lambda *_: {})
    return mcp_server.build_server(None, tmp_path, HOST)


@pytest.fixture
def public_client(public_server):
    app = public_server.streamable_http_app(
        stateless_http=True, json_response=True, transport_security=mcp_server.transport_security("127.0.0.1", HOST)
    )
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}, follow_redirects=False) as client:
        client.store = public_server.store
        yield client


@pytest.fixture
def owner(public_client, issue_link):
    device = Authenticator()
    token = issue_link()
    assert finish(public_client, device.register(begin(public_client, token)), token).status_code == 200
    return device


def register(client, **changes):
    metadata = {"client_name": "Claude", "redirect_uris": [CALLBACK], "token_endpoint_auth_method": "none", **changes}
    return client.post("/register", json=metadata)


def authorize_url(client_id, **changes):
    query = {
        "client_id": client_id,
        "redirect_uri": CALLBACK,
        "response_type": "code",
        "code_challenge": CHALLENGE,
        "code_challenge_method": "S256",
        "state": "client-state",
        "resource": RESOURCE,
        **changes,
    }
    return f"{ORIGIN}/authorize?{urlencode({key: value for key, value in query.items() if value is not None})}"


def ask(client, client_id, **changes):
    """Open /authorize and return its redirect."""
    response = client.get(authorize_url(client_id, **changes))
    assert response.status_code == 302
    return response.headers["Location"]


def approval_request(client, client_id, **changes):
    page = urlsplit(ask(client, client_id, **changes))
    assert f"{page.scheme}://{page.netloc}{page.path}" == f"{ORIGIN}/passkey/approve"
    return parse_qs(page.query)["request"][0]


def shown(client, request):
    """Return what the approval page tells its script."""
    response = client.get("/passkey/approve", params={"request": request})
    assert response.status_code == 200
    return json.loads(unescape(response.text.partition('data-approval="')[2].partition('"')[0]))


def confirm(client, request):
    """Type the code from the page into the host command."""
    client.store.confirm(shown(client, request)["code"])


def approve(client, owner, request):
    confirm(client, request)
    options = client.post("/passkey/approve/options", json={"request": request})
    assert options.status_code == 200
    return client.post("/passkey/approve", json={"request": request, "credential": owner.authenticate(options.json())})


def redeem(client, client_id, grant_type="authorization_code", **fields):
    return client.post("/token", data={"client_id": client_id, "grant_type": grant_type, **fields})


def redeem_code(client, client_id, code, verifier=VERIFIER):
    return redeem(client, client_id, code=code, redirect_uri=CALLBACK, code_verifier=verifier)


def refresh(client, client_id, tokens):
    return redeem(client, client_id, "refresh_token", refresh_token=tokens["refresh_token"])


def approved_code(client, owner, client_id):
    response = approve(client, owner, approval_request(client, client_id))
    assert response.status_code == 200
    return parse_qs(urlsplit(response.json()["redirect"]).query)["code"][0]


def connect(client, owner):
    client_id = register(client).json()["client_id"]
    tokens = redeem_code(client, client_id, approved_code(client, owner, client_id))
    assert tokens.status_code == 200
    return client_id, tokens.json()


def call(client, access_token, tool, **arguments):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
    return client.post("/mcp", json=body, headers={**RPC_HEADERS, "Authorization": f"Bearer {access_token}"})


class MemoryStorage:
    tokens = client_info = None

    async def get_tokens(self):
        return self.tokens

    async def set_tokens(self, tokens):
        self.tokens = tokens

    async def get_client_info(self):
        return self.client_info

    async def set_client_info(self, client_info):
        self.client_info = client_info


def test_sdk_client_discovers_registers_gets_approval_and_refreshes(public_server, tmp_path, public_client, owner):
    """The SDK client follows the 401 through metadata, registration, PKCE and the token endpoint by itself."""
    paths = []
    callback = {}
    storage = MemoryStorage()

    async def open_browser(url):
        location = public_client.get(url).headers["Location"]
        request = parse_qs(urlsplit(location).query)["request"][0]
        redirect = approve(public_client, owner, request).json()["redirect"]
        assert redirect.startswith("http://localhost:3030/callback?")
        callback.update(parse_qsl(urlsplit(redirect).query))

    async def wait_for_callback():
        return AuthorizationCodeResult(code=callback["code"], state=callback["state"], iss=callback["iss"])

    def serve(request):
        # The running app belongs to the test client, so relay to it instead of starting a second one.
        paths.append(request.url.path)
        headers = {key: value for key, value in request.headers.items() if key not in ("host", "content-length")}
        response = public_client.request(request.method, str(request.url), content=request.content, headers=headers)
        return httpx2.Response(response.status_code, headers=dict(response.headers), content=response.content)

    async def session():
        metadata = OAuthClientMetadata(client_name="SDK", redirect_uris=["http://localhost:3030/callback"])
        auth = OAuthClientProvider(RESOURCE, metadata, storage, open_browser, wait_for_callback)
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(serve), auth=auth) as client:
            body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            first = await client.post(RESOURCE, json=body, headers=RPC_HEADERS)
            issued = storage.tokens
            auth.context.token_expiry_time = time.time() - 1
            second = await client.post(RESOURCE, json=body, headers=RPC_HEADERS)
            return first, issued, second

    first, issued, second = asyncio.run(session())
    for response in (first, second):
        assert response.status_code == 200
        assert "search_messages" in {tool["name"] for tool in response.json()["result"]["tools"]}
    assert "/.well-known/oauth-protected-resource/mcp" in paths
    assert "/.well-known/oauth-authorization-server" in paths
    assert paths.count("/register") == 1 and paths.count("/token") == 2
    assert issued.expires_in == 3600
    assert storage.tokens.access_token != issued.access_token and storage.tokens.refresh_token != issued.refresh_token


def test_every_mcp_request_needs_a_live_access_token(public_client, owner, tmp_path):
    _, tokens = connect(public_client, owner)
    _, foreign = connect(public_client, owner)
    _, expired = connect(public_client, owner)
    with PasskeyStore(tmp_path, {}).connect() as db:
        db.execute("UPDATE grants SET resource = 'https://old.example/mcp' WHERE id = 2")
        db.execute("UPDATE tokens SET expires = ? WHERE grant_id = 3", (int(time.time()),))
    assert call(public_client, tokens["access_token"], "list_recent").status_code == 200
    refused = ["", "x", "é", "a" * 43, tokens["refresh_token"], foreign["access_token"], expired["access_token"]]
    headers = [{}, {"Authorization": "Basic eDp4"}]
    headers += [{"Authorization": f"Bearer {token}".encode()} for token in refused]
    # POST comes first because an accepted GET would stream without end instead of failing here.
    for method in ("POST", "DELETE", "OPTIONS", "GET"):
        for header in headers:
            response = public_client.request(method, "/mcp", headers=header)
            assert response.status_code == 401
            metadata = f'resource_metadata="{ORIGIN}/.well-known/oauth-protected-resource/mcp"'
            assert metadata in response.headers["WWW-Authenticate"]


def test_public_mcp_accepts_only_the_public_host_and_origin(public_client, owner):
    _, tokens = connect(public_client, owner)
    headers = {**RPC_HEADERS, "Authorization": f"Bearer {tokens['access_token']}"}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    assert public_client.post("/mcp", json=body, headers=headers).status_code == 200
    for change, status in [({"Host": "localhost:8081"}, 421), ({"Origin": "https://other.example"}, 403)]:
        assert public_client.post("/mcp", json=body, headers={**headers, **change}).status_code == status


def test_code_needs_its_verifier_and_client(public_client, owner):
    client_id = register(public_client).json()["client_id"]
    other_id = register(public_client).json()["client_id"]
    code = approved_code(public_client, owner, client_id)
    assert redeem_code(public_client, client_id, code, "w" * 43).json()["error"] == "invalid_grant"
    assert redeem_code(public_client, other_id, code).json()["error"] == "invalid_grant"
    assert redeem_code(public_client, client_id, code).status_code == 200


def test_expired_code_is_refused(public_client, owner, tmp_path):
    client_id = register(public_client).json()["client_id"]
    code = approved_code(public_client, owner, client_id)
    with PasskeyStore(tmp_path, {}).connect() as db:
        assert 0 < db.execute("SELECT expires FROM tokens").fetchone()[0] - time.time() <= 60
        db.execute("UPDATE tokens SET expires = ?", (int(time.time()),))
    assert redeem_code(public_client, client_id, code).json()["error"] == "invalid_grant"


def test_reusing_a_code_ends_the_access_it_gave(public_client, owner, tmp_path):
    client_id = register(public_client).json()["client_id"]
    code = approved_code(public_client, owner, client_id)
    tokens = redeem_code(public_client, client_id, code).json()
    # The reuse still counts 29 days later and after an exchange that discards expired tokens.
    with PasskeyStore(tmp_path, {}).connect() as db:
        db.execute("UPDATE tokens SET expires = expires - ?", (29 * 24 * 3600,))
    tokens = refresh(public_client, client_id, tokens).json()
    assert redeem_code(public_client, client_id, code).json()["error"] == "invalid_grant"
    assert call(public_client, tokens["access_token"], "list_recent").status_code == 401


def test_refresh_rotates_and_reuse_ends_only_that_grant(public_client, owner):
    client_id, first = connect(public_client, owner)
    _, unrelated = connect(public_client, owner)
    second = refresh(public_client, client_id, first).json()
    assert second["refresh_token"] != first["refresh_token"]
    # A request sent before the refresh still succeeds.
    assert call(public_client, first["access_token"], "list_recent").status_code == 200
    assert refresh(public_client, client_id, first).json()["error"] == "invalid_grant"
    assert call(public_client, second["access_token"], "list_recent").status_code == 401
    assert refresh(public_client, client_id, second).json()["error"] == "invalid_grant"
    assert call(public_client, unrelated["access_token"], "list_recent").status_code == 200


def test_another_client_cannot_use_or_end_a_refresh_token(public_client, owner):
    client_id, tokens = connect(public_client, owner)
    other_id = register(public_client).json()["client_id"]
    current = refresh(public_client, client_id, tokens).json()
    for stolen in (tokens, current):
        assert refresh(public_client, other_id, stolen).json()["error"] == "invalid_grant"
    assert call(public_client, current["access_token"], "list_recent").status_code == 200


def test_refresh_token_ends_after_thirty_days(public_client, owner, tmp_path):
    client_id, tokens = connect(public_client, owner)
    with PasskeyStore(tmp_path, {}).connect() as db:
        expires = db.execute("SELECT expires FROM tokens WHERE kind = 'refresh'").fetchone()[0]
        assert 0 <= time.time() + 30 * 24 * 3600 - expires < 60
        db.execute("UPDATE tokens SET expires = ? WHERE kind = 'refresh'", (int(time.time()),))
    assert refresh(public_client, client_id, tokens).json()["error"] == "invalid_grant"


def test_exchange_discards_expired_tokens(public_client, owner, tmp_path):
    connect(public_client, owner)
    with PasskeyStore(tmp_path, {}).connect() as db:
        db.execute("UPDATE tokens SET expires = 0")
    connect(public_client, owner)
    with PasskeyStore(tmp_path, {}).connect() as db:
        assert {row[0] for row in db.execute("SELECT grant_id FROM tokens")} == {2}
        # The grant row marks the client as approved, which keeps it registered.
        assert db.execute("SELECT count(*) FROM grants").fetchone()[0] == 2


def test_registered_scope_survives_refresh(public_client, owner):
    client_id = register(public_client, scope="mail other").json()["client_id"]
    approved = approve(public_client, owner, approval_request(public_client, client_id, scope="mail"))
    code = parse_qs(urlsplit(approved.json()["redirect"]).query)["code"][0]
    tokens = redeem_code(public_client, client_id, code).json()
    assert tokens["scope"] == "mail"
    renewed = redeem(public_client, client_id, "refresh_token", refresh_token=tokens["refresh_token"], scope="mail")
    assert renewed.json()["scope"] == "mail"


def test_refresh_reports_the_scope_the_access_token_has(public_client, owner, public_server):
    client_id = register(public_client, scope="mail other").json()["client_id"]
    approved = approve(public_client, owner, approval_request(public_client, client_id, scope="mail other"))
    code = parse_qs(urlsplit(approved.json()["redirect"]).query)["code"][0]
    tokens = redeem_code(public_client, client_id, code).json()
    renewed = redeem(
        public_client, client_id, "refresh_token", refresh_token=tokens["refresh_token"], scope="mail"
    ).json()
    access = asyncio.run(public_server.oauth.load_access_token(renewed["access_token"]))
    assert renewed["scope"].split() == access.scopes


def test_client_can_revoke_its_own_tokens_and_stays_approved(public_client, owner, tmp_path):
    client = register(public_client, token_endpoint_auth_method="client_secret_post").json()
    credentials = {"client_id": client["client_id"], "client_secret": client["client_secret"]}
    code = approved_code(public_client, owner, client["client_id"])
    exchange = {"grant_type": "authorization_code", "code": code, "code_verifier": VERIFIER, "redirect_uri": CALLBACK}
    assert public_client.post("/token", data={**exchange, "client_id": client["client_id"]}).status_code == 401
    tokens = public_client.post("/token", data={**exchange, **credentials}).json()
    assert public_client.post("/revoke", data={**credentials, "token": tokens["refresh_token"]}).status_code == 200
    assert call(public_client, tokens["access_token"], "list_recent").status_code == 401
    with PasskeyStore(tmp_path, {}).connect() as db:
        assert db.execute("SELECT count(*) FROM grants").fetchone()[0] == 1


def test_revoke_command_ends_tokens_codes_clients_and_waiting_approvals(
    public_client, owner, tmp_path, monkeypatch, capsys
):
    client_id, tokens = connect(public_client, owner)
    code = approved_code(public_client, owner, client_id)
    waiting = approval_request(public_client, client_id)
    status, output = run_mcp(monkeypatch, capsys, "revoke", global_options=("--archive-root", str(tmp_path)))
    assert status == 0 and "Revoked" in output
    assert call(public_client, tokens["access_token"], "list_recent").status_code == 401
    assert refresh(public_client, client_id, tokens).status_code == 401
    assert redeem_code(public_client, client_id, code).status_code == 401
    assert approve(public_client, owner, waiting).status_code == 403
    with PasskeyStore(tmp_path, {}).connect() as db:
        assert [db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("clients", "grants", "tokens")] == [
            0
        ] * 3
    # Passkeys stay, so the owner can approve a new connection.
    assert call(public_client, connect(public_client, owner)[1]["access_token"], "list_recent").status_code == 200


def list_clients(monkeypatch, capsys, tmp_path):
    capsys.readouterr()  # Leave out what the server logged before.
    status, output = run_mcp(monkeypatch, capsys, "clients", global_options=("--archive-root", str(tmp_path)))
    assert status == 0
    header, *rows = output.splitlines()
    return [dict(zip(header.split("\t"), row.split("\t"), strict=True)) for row in rows]


def test_clients_command_shows_each_approved_client(public_client, owner, tmp_path, monkeypatch, capsys):
    register(public_client)  # Never approved, so not listed.
    client_id, _ = connect(public_client, owner)
    approved_code(public_client, owner, client_id)
    other = "https://other.example/callback"
    name = "Claude\t\x1b[2J\n9\tclaude.ai" + "x" * 100
    second = register(public_client, client_name=name, redirect_uris=[other]).json()["client_id"]
    assert approve(public_client, owner, approval_request(public_client, second, redirect_uri=other)).status_code == 200
    logged = capsys.readouterr().err
    first, last = list_clients(monkeypatch, capsys, tmp_path)
    assert (first["ID"], first["Redirect host"], first["Access"]) == ("1", "client.example", "active")
    assert first["Name supplied by the client"] == "Claude"
    assert first["Approved"].startswith("20") and first["Last used"].startswith("20")
    assert (last["ID"], last["Redirect host"], last["Last used"]) == ("3", "other.example", "never")
    shown = last["Name supplied by the client"]
    assert shown.isprintable() and shown.startswith("Claude \ufffd[2J 9 claude.ai") and len(shown) == 60
    # The server's log names the approval as the list does.
    assert "Approved an MCP client for other.example. To end its access: ownmail mcp revoke 3" in logged
    assert logged.count("Approved") == 3


def test_an_approval_logs_no_secret(public_client, owner, capsys):
    request = approval_request(public_client, register(public_client).json()["client_id"])
    response = approve(public_client, owner, request)
    line = capsys.readouterr().err
    code = parse_qs(urlsplit(response.json()["redirect"]).query)["code"][0]
    assert "client.example" in line and not any(text in line for text in (code, request, "client-state"))


def test_revoke_command_can_end_one_client(public_client, owner, tmp_path, monkeypatch, capsys):
    mistaken, lost = connect(public_client, owner)
    _, kept = connect(public_client, owner)
    code = approved_code(public_client, owner, mistaken)
    options = {"global_options": ("--archive-root", str(tmp_path))}
    # Either approval of the client names it.
    assert run_mcp(monkeypatch, capsys, "revoke", "3", **options)[0] == 0
    assert call(public_client, lost["access_token"], "list_recent").status_code == 401
    assert refresh(public_client, mistaken, lost).status_code == 401
    assert redeem_code(public_client, mistaken, code).status_code == 401
    assert call(public_client, kept["access_token"], "list_recent").status_code == 200
    assert [row["ID"] for row in list_clients(monkeypatch, capsys, tmp_path)] == ["2"]
    for unknown in ("1", "0", str(2**63)):
        status, output = run_mcp(monkeypatch, capsys, "revoke", unknown, **options)
        assert status == 1 and "No approved client" in output
    assert call(public_client, kept["access_token"], "list_recent").status_code == 200


def test_last_use_is_recorded_at_intervals(public_client, owner, tmp_path):
    _, tokens = connect(public_client, owner)
    store = PasskeyStore(tmp_path, {})

    def last_use_after(seconds):
        with store.connect() as db:
            db.execute("UPDATE grants SET last_used = ?", (int(time.time()) - seconds,))
        assert call(public_client, tokens["access_token"], "list_recent").status_code == 200
        return time.time() - store.list_clients()[0]["last_used"]

    assert last_use_after(200) >= 200
    assert last_use_after(300) < 100


@pytest.mark.parametrize("recorded", [True, False], ids=["columns", "no columns yet"])
@pytest.mark.parametrize("lock", ["BEGIN IMMEDIATE", "BEGIN; SELECT * FROM grants"], ids=["writer", "reader"])
def test_request_is_answered_when_its_use_cannot_be_recorded(public_client, owner, tmp_path, lock, recorded):
    _, tokens = connect(public_client, owner)
    store = PasskeyStore(tmp_path, {})
    public_client.store.lock_timeout = 0
    with closing(sqlite3.connect(store.path, isolation_level=None)) as other:
        if recorded:
            other.execute("UPDATE grants SET last_used = NULL")
        else:
            other.execute("ALTER TABLE grants DROP COLUMN approved")
            other.execute("ALTER TABLE grants DROP COLUMN last_used")
        for statement in lock.split("; "):
            other.execute(statement).fetchall()
        assert call(public_client, tokens["access_token"], "list_recent").status_code == 200
    assert store.list_clients()[0]["last_used"] is None
    # The next request records it.
    assert call(public_client, tokens["access_token"], "list_recent").status_code == 200
    assert store.list_clients()[0]["last_used"] is not None


def test_client_without_valid_tokens_is_listed_as_ended(public_client, owner, tmp_path, monkeypatch, capsys):
    connect(public_client, owner)
    with PasskeyStore(tmp_path, {}).connect() as db:
        # The used code stays in the store, to detect its reuse.
        db.execute("UPDATE tokens SET expires = 0 WHERE used IS NULL")
    assert [row["Access"] for row in list_clients(monkeypatch, capsys, tmp_path)] == ["ended"]


def test_client_from_before_the_times_keeps_its_access(public_client, owner, tmp_path, monkeypatch, capsys):
    _, tokens = connect(public_client, owner)
    with closing(sqlite3.connect(PasskeyStore(tmp_path, {}).path)) as db:
        db.execute("ALTER TABLE grants DROP COLUMN approved")
        db.execute("ALTER TABLE grants DROP COLUMN last_used")
    [row] = list_clients(monkeypatch, capsys, tmp_path)
    assert (row["Approved"], row["Last used"], row["Access"]) == ("unknown", "unknown", "active")
    assert call(public_client, tokens["access_token"], "list_recent").status_code == 200
    [row] = list_clients(monkeypatch, capsys, tmp_path)
    assert row["Approved"] == "unknown" and row["Last used"].startswith("20")


def test_times_that_an_approval_lacks_are_unknown(public_client, owner, tmp_path, monkeypatch, capsys):
    """The previous release approves without them, also after this one was in use."""
    client_id = register(public_client).json()["client_id"]
    approved_code(public_client, owner, client_id)
    approved_code(public_client, owner, client_id)

    def times(grant_without):
        with PasskeyStore(tmp_path, {}).connect() as db:
            db.execute("UPDATE grants SET approved = iif(id = ?, NULL, 1000000000)", (grant_without,))
        [row] = list_clients(monkeypatch, capsys, tmp_path)
        return row["Approved"][:10], row["Last used"]

    assert times(grant_without=2) == ("unknown", "unknown")
    assert times(grant_without=1) == ("2001-09-09", "unknown")
    assert times(grant_without=None) == ("2001-09-09", "never")


def test_clients_command_shows_names_that_the_output_cannot_encode(public_client, owner, tmp_path, monkeypatch):
    for name in ("\u97d3 mail", "Claude"):
        approved_code(public_client, owner, register(public_client, client_name=name).json()["client_id"])
    monkeypatch.setattr(json_reads, "load_config", lambda *_: {})
    monkeypatch.setattr(sys, "argv", ["ownmail", "--archive-root", str(tmp_path), "mcp", "clients"])
    written = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(written, encoding="cp1252"))
    cli.main()
    sys.stdout.flush()
    rows = written.getvalue().decode("cp1252").splitlines()[1:]
    assert [row.split("\t")[-1] for row in rows] == ["\\u97d3 mail", "Claude"]


class ClosedLog(io.StringIO):
    def __init__(self, error):
        super().__init__()
        self.error = error

    def write(self, _text):
        raise self.error


@pytest.mark.parametrize("error", [ValueError("I/O operation on closed file."), BrokenPipeError()])
def test_approval_reaches_the_client_without_a_log(public_client, owner, tmp_path, monkeypatch, error):
    client_id = register(public_client).json()["client_id"]
    request = approval_request(public_client, client_id)
    confirm(public_client, request)
    options = public_client.post("/passkey/approve/options", json={"request": request}).json()
    answer = {"request": request, "credential": owner.authenticate(options)}
    if os.name != "nt":
        (tmp_path / "ownmail-mcp-auth.db").chmod(0o644)  # The store warns about this on the same request.
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stderr", ClosedLog(error))
        response = public_client.post("/passkey/approve", json=answer)
    assert response.status_code == 200
    code = parse_qs(urlsplit(response.json()["redirect"]).query)["code"][0]
    assert redeem_code(public_client, client_id, code).status_code == 200


def test_revoke_during_an_exchange_issues_nothing(public_server, public_client, owner):
    client_id = register(public_client).json()["client_id"]
    code = approved_code(public_client, owner, client_id)

    async def exchange():
        client = await public_server.oauth.get_client(client_id)
        loaded = await public_server.oauth.load_authorization_code(client, code)
        public_server.store.revoke_clients()
        await public_server.oauth.exchange_authorization_code(client, loaded)

    with pytest.raises(mcp_oauth.TokenError):
        asyncio.run(exchange())


def test_overlapping_exchanges_of_one_code_issue_tokens_once(public_server, public_client, owner):
    """A second server process on the same store can load a code before the first one uses it."""
    client_id = register(public_client).json()["client_id"]
    code = approved_code(public_client, owner, client_id)
    oauth = public_server.oauth
    client = asyncio.run(oauth.get_client(client_id))
    loaded = [asyncio.run(oauth.load_authorization_code(client, code)) for _ in range(2)]
    assert asyncio.run(oauth.exchange_authorization_code(client, loaded[0])).access_token
    with pytest.raises(mcp_oauth.TokenError):
        asyncio.run(oauth.exchange_authorization_code(client, loaded[1]))


def test_store_holds_only_digests_of_codes_and_tokens(public_client, owner, tmp_path):
    client_id, tokens = connect(public_client, owner)
    code = approved_code(public_client, owner, client_id)
    stored = PasskeyStore(tmp_path, {}).path.read_bytes()
    for secret in (tokens["access_token"], tokens["refresh_token"], code):
        assert secret.encode() not in stored and sha256(secret.encode()).digest() in stored


def test_approval_returns_the_code_and_state_to_the_registered_client(public_client, owner):
    client_id = register(public_client).json()["client_id"]
    response = approve(public_client, owner, approval_request(public_client, client_id))
    location, _, query = response.json()["redirect"].partition("?")
    assert location == CALLBACK and parse_qs(query)["state"] == ["client-state"]
    assert response.headers["Cache-Control"] == "no-store"


def test_redirect_to_the_client_names_the_advertised_issuer(public_client, owner):
    """A client compares the two, so that it does not send a code from here to another server (RFC 9207)."""
    metadata = public_client.get("/.well-known/oauth-authorization-server").json()
    assert metadata["authorization_response_iss_parameter_supported"] is True
    client_id = register(public_client).json()["client_id"]
    redirect = approve(public_client, owner, approval_request(public_client, client_id)).json()["redirect"]
    assert parse_qs(urlsplit(redirect).query)["iss"] == [metadata["issuer"]]


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_authorize_shows_an_error_without_redirecting_or_quoting_the_request(public_client, owner, method):
    """Anyone can register a client, so a redirect would let a link or form for this server open any site."""
    callback = f"{CALLBACK}?error=visit-other.example"
    client_id = register(public_client, redirect_uris=[callback]).json()["client_id"]
    url = authorize_url(client_id, redirect_uri=callback, scope="visit-other.example")
    form = dict(parse_qsl(urlsplit(url).query))
    response = public_client.get(url) if method == "GET" else public_client.post("/authorize", data=form)
    assert response.status_code == 400 and "Location" not in response.headers
    assert "invalid_scope" in response.text and "other.example" not in response.text


def test_browser_clients_can_read_the_metadata(public_client, owner):
    headers = {"Origin": "https://client.example", "Access-Control-Request-Method": "GET"}
    response = public_client.options("/.well-known/oauth-authorization-server", headers=headers)
    assert response.status_code == 200 and response.headers["Access-Control-Allow-Origin"] == "*"


def test_approval_page_escapes_the_destination_and_leaves_out_the_client_name(public_client, owner):
    callback = 'https://client".example/callback'
    client_id = register(public_client, redirect_uris=[callback]).json()["client_id"]
    request = approval_request(public_client, client_id, redirect_uri=callback)
    data = shown(public_client, request)
    assert re.fullmatch("[A-Z2-7]{4}-[A-Z2-7]{4}-[A-Z2-7]{4}", data.pop("code"))
    assert data == {"request": request, "destination": 'client".example'}
    response = public_client.get("/passkey/approve", params={"request": request})
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
    nonce = response.headers["Content-Security-Policy"].partition("'nonce-")[2].partition("'")[0]
    assert response.text.count(nonce) == 2


def test_approval_page_explains_an_invalid_request_and_a_missing_passkey(public_client, owner, tmp_path):
    client_id = register(public_client).json()["client_id"]
    request = approval_request(public_client, client_id)
    for invalid in ({}, {"request": "é"}, {"request": request[:-1]}, {"request": "a" + request}):
        response = public_client.get("/passkey/approve", params=invalid)
        assert response.status_code == 400 and "Connect again" in response.text
    store = PasskeyStore(tmp_path, {})
    store.reset()
    # A link that nobody has opened yet is not a passkey.
    store.issue(HOST, "Phone")
    response = public_client.get("/passkey/approve", params={"request": request})
    assert response.status_code == 403 and "passkey enroll" in response.text


def test_a_passkey_answer_approves_only_the_request_it_was_made_for(public_client, owner):
    client_id = register(public_client).json()["client_id"]
    first = approval_request(public_client, client_id)
    other = approval_request(public_client, client_id, state="other")
    confirm(public_client, first)
    confirm(public_client, other)
    signed_in = owner.authenticate(begin(public_client))
    assert public_client.post("/passkey/approve", json={"request": first, "credential": signed_in}).status_code == 401
    options = public_client.post("/passkey/approve/options", json={"request": first}).json()
    answer = owner.authenticate(options)
    cookie = public_client.cookies[COOKIE]

    def submit(request):
        public_client.cookies.clear()
        public_client.cookies.set(COOKIE, cookie)
        return public_client.post("/passkey/approve", json={"request": request, "credential": answer}).status_code

    assert [submit(other), submit(first), submit(first)] == [403, 200, 401]


def test_an_unknown_passkey_cannot_approve(public_client, owner):
    stranger = Authenticator()
    stranger.handle = owner.handle
    request = approval_request(public_client, register(public_client).json()["client_id"])
    assert approve(public_client, stranger, request).status_code == 401


def start_approval(client, request):
    return client.post("/passkey/approve/options", json={"request": request}).status_code


def test_passkey_step_needs_the_code_of_that_exact_request(public_client, owner, tmp_path, monkeypatch, capsys):
    client_id = register(public_client).json()["client_id"]
    request = approval_request(public_client, client_id)
    others = [
        approval_request(public_client, client_id),
        approval_request(public_client, client_id, state="other"),
        approval_request(public_client, register(public_client).json()["client_id"]),
    ]
    assert start_approval(public_client, request) == 409
    with PasskeyStore(tmp_path, {}).connect() as db:
        # Strangers can come this far, so nothing may be written.
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'confirmations'").fetchone()
    code = shown(public_client, request)["code"]
    status, output = run_mcp(monkeypatch, capsys, "approve", code, global_options=("--archive-root", str(tmp_path)))
    assert status == 0 and "If you started this connection yourself" in output and "page shows it" in output
    assert [start_approval(public_client, other) for other in others] == [409] * 3
    assert start_approval(public_client, request) == 200


def test_code_may_be_typed_with_misread_letters_and_no_hyphens(public_client, owner):
    public_client.store.confirm("018abcdef234")
    assert public_client.store.confirmed("OIBABCDEF234")


def test_approval_needs_the_confirmation_even_if_its_table_is_gone(public_client, owner):
    request = approval_request(public_client, register(public_client).json()["client_id"])
    confirm(public_client, request)
    options = public_client.post("/passkey/approve/options", json={"request": request}).json()
    with public_client.store.connect() as db:
        db.execute("DROP TABLE confirmations")
    answer = {"request": request, "credential": owner.authenticate(options)}
    assert public_client.post("/passkey/approve", json=answer).status_code == 409


def test_confirmation_works_once(public_client, owner):
    request = approval_request(public_client, register(public_client).json()["client_id"])
    confirm(public_client, request)
    answers = []
    for _ in range(2):  # Two ceremonies that both start while the code is confirmed.
        options = public_client.post("/passkey/approve/options", json={"request": request}).json()
        answers.append((owner.authenticate(options), public_client.cookies[COOKIE]))
    statuses = []
    for answer, cookie in answers:
        public_client.cookies.clear()
        public_client.cookies.set(COOKIE, cookie)
        response = public_client.post("/passkey/approve", json={"request": request, "credential": answer})
        statuses.append(response.status_code)
    assert statuses == [200, 409]
    assert start_approval(public_client, request) == 409


def test_confirmation_expires_before_and_during_the_passkey_step(public_client, owner, tmp_path):
    request = approval_request(public_client, register(public_client).json()["client_id"])
    confirm(public_client, request)
    options = public_client.post("/passkey/approve/options", json={"request": request}).json()
    with PasskeyStore(tmp_path, {}).connect() as db:
        remaining = db.execute("SELECT expires FROM confirmations").fetchone()[0] - time.time()
        assert 290 < remaining <= 300
        db.execute("UPDATE confirmations SET expires = ?", (int(time.time()),))
    answer = {"request": request, "credential": owner.authenticate(options)}
    assert public_client.post("/passkey/approve", json=answer).status_code == 409
    assert start_approval(public_client, request) == 409
    # The same page can go on after another run of the command.
    assert approve(public_client, owner, request).status_code == 200


@pytest.mark.parametrize("code", ["", "ABCD-EFGH", "ABCD-EFGH-IJKLM", "ABCD-EFGH-IJK9"])
def test_approve_command_refuses_what_is_no_code(public_client, owner, tmp_path, monkeypatch, capsys, code):
    status, output = run_mcp(monkeypatch, capsys, "approve", code, global_options=("--archive-root", str(tmp_path)))
    assert status == 1 and "12 letters and digits" in output


def sleep_host(monkeypatch, seconds):
    """Advance only the clock that counts while the host sleeps; its name depends on the system."""
    sleep_clock = time.CLOCK_MONOTONIC_RAW if sys.platform == "darwin" else time.CLOCK_BOOTTIME
    clock_gettime = time.clock_gettime
    monkeypatch.setattr(
        time, "clock_gettime", lambda clock: clock_gettime(clock) + (seconds if clock == sleep_clock else 0)
    )


def test_approval_expires(public_client, owner, monkeypatch):
    request = approval_request(public_client, register(public_client).json()["client_id"])
    sleep_host(monkeypatch, 601)
    assert public_client.post("/passkey/approve/options", json={"request": request}).status_code == 403


def test_strangers_cannot_push_out_the_owners_ceremony_or_approval(public_client, owner):
    request = approval_request(public_client, register(public_client).json()["client_id"])
    confirm(public_client, request)
    options = public_client.post("/passkey/approve/options", json={"request": request}).json()
    cookie = public_client.cookies[COOKIE]
    for _ in range(150):
        begin(public_client)
        public_client.post("/passkey/approve/options", json={"request": request})
    public_client.cookies.clear()
    public_client.cookies.set(COOKIE, cookie)
    answer = {"request": request, "credential": owner.authenticate(options)}
    assert public_client.post("/passkey/approve", json=answer).status_code == 200


def test_unused_registrations_are_bounded_without_dropping_connected_clients(public_client, owner, monkeypatch):
    monkeypatch.setattr(mcp_oauth, "MAX_UNUSED_CLIENTS", 2)
    client_id, tokens = connect(public_client, owner)
    unused = [register(public_client).json()["client_id"] for _ in range(3)]

    def known(identifier):
        return public_client.get(authorize_url(identifier)).status_code == 302

    assert [known(identifier) for identifier in unused] == [False, True, True]
    assert refresh(public_client, client_id, tokens).status_code == 200
    # Reuse ends the access, but the owner can approve the same client again.
    assert refresh(public_client, client_id, tokens).status_code == 400
    for _ in range(3):
        register(public_client)
    assert known(client_id)


def test_newer_registrations_do_not_end_a_waiting_approval(public_client, owner, monkeypatch):
    monkeypatch.setattr(mcp_oauth, "MAX_UNUSED_CLIENTS", 2)
    client_id = register(public_client).json()["client_id"]
    waiting = approval_request(public_client, client_id)
    for _ in range(3):
        register(public_client)
    response = approve(public_client, owner, waiting)
    assert response.status_code == 200
    code = parse_qs(urlsplit(response.json()["redirect"]).query)["code"][0]
    assert redeem_code(public_client, client_id, code).status_code == 200


def test_approval_request_leaves_out_the_client_secret(public_server, public_client, owner):
    client = register(public_client, token_endpoint_auth_method="client_secret_post").json()
    pending = public_server.oauth.pending(approval_request(public_client, client["client_id"]))
    assert client["client_secret"] not in json.dumps(pending)


@pytest.mark.parametrize(
    "uri",
    [
        "javascript:alert(1)//",
        "http://client.example/callback",
        "myapp://callback",
        "https://claude.ai@client.example/callback",
        "https://client.example/callback#fragment",
        "https://client.example/callback?iss=https://other.example",
        "https://client.example/callback?%69ss=",
    ],
)
def test_registration_refuses_unsafe_redirects(public_client, owner, uri):
    response = register(public_client, redirect_uris=[CALLBACK, uri])
    assert response.status_code == 400 and response.json()["error"] == "invalid_redirect_uri"


@pytest.mark.parametrize(
    "uri",
    [
        "http://localhost:3030/callback",
        "http://127.0.0.1:3030/callback",
        "http://[::1]:3030/callback",
        "https://client.example/callback?issue=1",
    ],
)
def test_registration_accepts_safe_redirects(public_client, owner, uri):
    assert register(public_client, redirect_uris=[uri]).status_code == 201


@pytest.mark.parametrize(
    ("listed", "uri", "accepted"),
    [
        ("client.example", CALLBACK, True),
        ("Client.Example:443", CALLBACK, True),
        ("client.example", "https://sub.client.example/callback", False),
        ("client.example", "https://client.example.evil.example/callback", False),
        ("client.example", "https://evil.example/client.example", False),
        ("client.example", "https://client.example:8443/callback", False),
        ("client.example:8443", "https://client.example:8443/callback", True),
        ("client.example", "http://localhost:3030/callback", False),
        ("localhost", "http://localhost:3030/callback", True),
        ("localhost", "http://127.0.0.1:3030/callback", False),
        ("[::1]", "http://[::1]:3030/callback", True),
        ("localhost:3030", "http://localhost:4040/callback", False),
        ("localhost:80", "http://localhost:80/callback", True),
        ("localhost:80", "https://localhost/callback", False),
        ("localhost:443", "https://localhost/callback", True),
        ("localhost:443", "http://localhost:5555/callback", False),
        ("127.0.0.1:443", "http://127.0.0.1:5555/callback", False),
        ("[::1]:443", "http://[::1]:5555/callback", False),
    ],
)
def test_registration_accepts_only_listed_redirect_hosts(public_server, public_client, owner, listed, uri, accepted):
    public_server.oauth.redirect_hosts = mcp_redirect_hosts({"mcp": {"redirect_hosts": [listed]}})
    assert register(public_client, redirect_uris=[uri]).status_code == (201 if accepted else 400)
    # One listed address does not carry another one in.
    both = register(public_client, redirect_uris=[uri, "https://other.example/callback"])
    assert both.status_code == 400 and both.json()["error"] == "invalid_redirect_uri"


@pytest.mark.parametrize("uris", [None, []])
def test_registration_needs_a_redirect_address(public_client, owner, uris):
    response = register(public_client, redirect_uris=uris)
    assert response.status_code == 400
    with public_client.store.connect() as db:
        assert db.execute("SELECT count(*) FROM clients").fetchone()[0] == 0


def test_a_host_that_left_the_list_cannot_be_approved(public_server, public_client, owner):
    client_id, tokens = connect(public_client, owner)
    request = approval_request(public_client, client_id)
    confirm(public_client, request)
    options = public_client.post("/passkey/approve/options", json={"request": request}).json()
    public_server.oauth.redirect_hosts = frozenset({"other.example"})
    answer = {"request": request, "credential": owner.authenticate(options)}
    assert public_client.post("/passkey/approve", json=answer).status_code == 403
    assert public_client.get("/passkey/approve", params={"request": request}).status_code == 400
    refused = public_client.get(authorize_url(client_id))
    assert refused.status_code == 400 and "unauthorized_client" in refused.text
    # The list does not end a connection that the owner approved before.
    assert refresh(public_client, client_id, tokens).status_code == 200


def test_registration_bounds_stored_metadata(public_client, owner):
    response = register(public_client, contacts=["x" * 5000])
    assert response.status_code == 400 and response.json()["error"] == "invalid_client_metadata"


@pytest.mark.parametrize("resource", ["https://other.example/mcp", None])
def test_authorize_refuses_a_client_that_does_not_name_this_server(public_client, owner, resource):
    """Such a client may send the token to another server."""
    client_id = register(public_client).json()["client_id"]
    response = public_client.get(authorize_url(client_id, resource=resource))
    assert response.status_code == 400 and "invalid_target" in response.text


@pytest.mark.parametrize(
    "path, limit", [("/register", 8192), ("/authorize", 65536), ("/token", 65536), ("/revoke", 65536)]
)
def test_oauth_endpoints_bound_the_request_body(public_client, owner, path, limit):
    assert public_client.post(path, content=b"x" * limit).status_code in (400, 401)
    assert public_client.post(path, content=b"x" * (limit + 1)).status_code == 413


def test_registration_flood_is_refused_while_connected_clients_keep_working(public_client, owner, monkeypatch):
    client_id, tokens = connect(public_client, owner)
    for _ in range(200):
        refused = register(public_client)
        if refused.status_code != 201:
            break
    assert refused.status_code == 429 and refused.headers["Retry-After"] == "1"
    # A client that runs in a web page can read the refusal too.
    assert refused.headers["Access-Control-Allow-Origin"] == "*"
    assert call(public_client, tokens["access_token"], "list_recent").status_code == 200
    assert refresh(public_client, client_id, tokens).status_code == 200
    now = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now + 1)
    assert register(public_client).status_code == 201


def test_requests_that_need_no_store_are_answered_while_it_is_locked(public_client, owner, tmp_path):
    _, tokens = connect(public_client, owner)
    with closing(sqlite3.connect(PasskeyStore(tmp_path, {}).path)) as other:
        other.execute("BEGIN EXCLUSIVE")
        assert public_client.get("/.well-known/oauth-authorization-server").status_code == 200
        assert public_client.post("/mcp", json={}).status_code == 401
        assert call(public_client, tokens["access_token"], "list_recent").status_code == 503
        assert public_client.get(authorize_url("any")).status_code == 503


@pytest.mark.parametrize("waiting", ["/mcp", "/register", "/token", "/passkey", "/passkey/sign-in/options"])
def test_a_request_waiting_for_the_store_does_not_hold_up_others(
    public_server, public_client, owner, monkeypatch, waiting
):
    _, tokens = connect(public_client, owner)
    reached, release = threading.Event(), threading.Event()
    timeouts = []
    connect_store = public_server.store.connect

    def slow_connect(**kwargs):
        reached.set()
        if not release.wait(5):
            timeouts.append(kwargs)
        return connect_store(**kwargs)

    monkeypatch.setattr(public_server.store, "connect", slow_connect)
    requests = {
        "/mcp": lambda: call(public_client, tokens["access_token"], "list_recent"),
        "/register": lambda: register(public_client),
        "/token": lambda: refresh(public_client, "unknown", tokens),
        "/passkey": lambda: public_client.get("/passkey"),
        "/passkey/sign-in/options": lambda: public_client.post("/passkey/sign-in/options", json={}),
    }
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(requests[waiting])
        assert reached.wait(5)
        assert public_client.get("/.well-known/oauth-authorization-server").status_code == 200
        release.set()
        assert pending.result().status_code < 500
    assert not timeouts


def test_revoke_command_waits_for_a_busy_store(public_client, owner, tmp_path, monkeypatch, capsys):
    client_id, _ = connect(public_client, owner)
    with closing(sqlite3.connect(PasskeyStore(tmp_path, {}).path, check_same_thread=False)) as other:
        other.execute("BEGIN IMMEDIATE")
        # Longer than a server waits.
        timer = threading.Timer(1.5, other.rollback)
        timer.start()
        status, _ = run_mcp(monkeypatch, capsys, "revoke", global_options=("--archive-root", str(tmp_path)))
        timer.join()
    assert status == 0
    assert public_client.get(authorize_url(client_id)).status_code == 400


def test_public_server_refuses_everything_until_a_store_exists(public_client):
    for method, path in [("POST", "/mcp"), ("POST", "/register"), ("GET", "/passkey"), ("GET", "/authorize")]:
        assert public_client.request(method, path).status_code == 503


def test_store_failure_during_a_request_is_refused(public_client, owner, public_server, monkeypatch):
    _, tokens = connect(public_client, owner)

    def fail(*_args):
        raise StoreUnavailable

    monkeypatch.setattr(public_server.oauth, "_load", fail)
    assert call(public_client, tokens["access_token"], "list_recent").status_code == 503


def test_passkey_pages_refuse_other_hosts_in_public_mode(public_client, owner, tmp_path):
    PasskeyStore(tmp_path, {}).issue("second.example", "Other")
    assert public_client.get("/passkey").status_code == 200
    assert public_client.get("/passkey", headers={"Host": "second.example"}).status_code == 403


def test_public_server_has_only_the_routes_that_ownmail_checked(public_server):
    """A path that a later SDK adds shows up here, so someone checks it before it goes public."""
    app = public_server.streamable_http_app(stateless_http=True, json_response=True)
    assert sorted(route.path for route in app.router.routes) == [
        "/.well-known/oauth-authorization-server",
        "/.well-known/oauth-protected-resource/mcp",
        "/authorize",
        "/mcp",
        "/passkey",
        "/passkey/approve",
        "/passkey/approve",
        "/passkey/approve/options",
        "/passkey/enroll",
        "/passkey/enroll/options",
        "/passkey/sign-in",
        "/passkey/sign-in/options",
        "/register",
        "/revoke",
        "/token",
    ]


def test_loopback_server_has_no_oauth_or_approval_routes(tmp_path, monkeypatch, issue_link):
    monkeypatch.setattr(json_reads, "load_config", lambda *_: {})
    issue_link()
    app = mcp_server.build_server(None, tmp_path).streamable_http_app(stateless_http=True, json_response=True)
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.get("/passkey").status_code == 200
        for path in (
            "/passkey/approve",
            "/authorize",
            "/register",
            "/token",
            "/.well-known/oauth-authorization-server",
        ):
            assert client.get(path).status_code == 404


def test_remote_results_omit_host_paths(tmp_path, monkeypatch, capsys):
    archive, identifier, path = store_message(tmp_path, b"Subject: Hello\nMessage-ID: <a@example.test>\n\nReadable\n")
    root = archive.archive_dir
    monkeypatch.setattr(json_reads, "load_config", lambda *_: {})
    local, remote = (mcp_server.build_server(None, root, host) for host in (None, HOST))

    def text(server, tool):
        result = asyncio.run(server.call_tool(tool, {"message_id": identifier, "body_limit": 5000}))
        return result.is_error, result.content[0].text

    expected = json.loads(text(local, "read_message")[1])
    assert expected.pop("original")["uri"].startswith("file:")
    assert text(remote, "read_message") == (False, json.dumps(expected, ensure_ascii=False))
    assert json.loads(text(remote, "read_thread")[1])["messages"] == [expected]
    next(root.rglob("*.eml")).unlink()
    capsys.readouterr()
    for tool in ("read_message", "read_thread"):
        assert str(tmp_path) in text(local, tool)[1]
        _, document = text(remote, tool)
        assert '"unavailable"' in document and str(tmp_path) not in document
        assert str(tmp_path) in capsys.readouterr().err


def test_remote_errors_about_the_request_keep_their_message(tmp_path, monkeypatch):
    monkeypatch.setattr(json_reads, "load_config", lambda *_: {})
    result = asyncio.run(mcp_server.build_server(None, tmp_path, HOST).call_tool("search_messages", {"query": "from:"}))
    error = json.loads(result.content[0].text)["error"]
    assert result.is_error and error["code"] == "invalid_query" and "server's log" not in error["message"]


def test_first_release_store_gains_oauth_tables_and_keeps_its_passkeys(tmp_path):
    store = PasskeyStore(tmp_path, {})
    with sqlite3.connect(store.path) as db:
        db.executescript(mcp_passkeys.SCHEMA)
        db.execute("INSERT INTO passkeys VALUES (1, ?, 'Phone', x'01', x'02', x'03', 0, 0, NULL)", (HOST,))
    db.close()
    assert [key["label"] for key in store.list_keys()] == ["Phone"]
    store.revoke_clients()
    with store.connect() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2


def test_signed_state_is_bound_to_its_purpose_process_and_lifetime(monkeypatch):
    state = SignedState()
    value = state.issue("approval", 60, {"a": 1})
    assert state.read("approval", value) == {"a": 1}
    assert state.read("sign-in", value) is None
    assert SignedState().read("approval", value) is None
    for invalid in (None, 1, "", ".", "é", "\ud800", value.partition(".")[0], value + "x"):
        assert state.read("approval", invalid) is None
    # Setting the wall clock back does not extend the lifetime.
    monkeypatch.setattr(time, "time", lambda: 0)
    assert state.read("approval", value) == {"a": 1}
    sleep_host(monkeypatch, 61)
    assert state.read("approval", value) is None


def serve_public(monkeypatch, capsys, tmp_path, *options):
    calls = []
    monkeypatch.setattr(mcp_server.MCPServer, "run", lambda _self, *args, **kwargs: calls.append(kwargs))
    status, output = run_mcp(monkeypatch, capsys, "serve", *options, global_options=("--archive-root", str(tmp_path)))
    return status, output, calls


@pytest.mark.parametrize(
    "url", ["mail.example", "http://mail.example", "https://mail.example/mcp", "https://127.0.0.1", "https://", ""]
)
def test_public_url_must_be_an_https_origin(monkeypatch, capsys, tmp_path, url):
    status, output, calls = serve_public(monkeypatch, capsys, tmp_path, "--public-url", url)
    assert status == 1 and not calls and "https://mail.example" in output


def test_serving_reads_and_shows_the_redirect_hosts(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(mcp_server.MCPServer, "run", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(json_reads, "load_config", lambda *_: {"mcp": {"redirect_hosts": ["client.example"]}})
    assert mcp_server.build_server(None, tmp_path, HOST).oauth.redirect_hosts == {"client.example"}
    assert mcp_server.serve("127.0.0.1", 8081, None, tmp_path, ORIGIN) == 0
    assert "these hosts can connect: client.example" in capsys.readouterr().err


@pytest.mark.parametrize("url", ["https://mail.example", "HTTPS://Mail.Example:443/"])
def test_public_serving_may_bind_any_address_and_asks_for_a_passkey(monkeypatch, capsys, tmp_path, url, issue_link):
    options = ("--public-url", url, "--host", "0.0.0.0")
    status, output, calls = serve_public(monkeypatch, capsys, tmp_path, *options)
    assert status == 0 and "https://mail.example/mcp at http://0.0.0.0:8081" in output
    assert "ownmail mcp passkey enroll --host mail.example" in output
    assert calls[0]["host"] == "0.0.0.0" and calls[0]["transport_security"].allowed_hosts == [HOST]
    issue_link()
    assert "passkey enroll" not in serve_public(monkeypatch, capsys, tmp_path, *options)[1]
