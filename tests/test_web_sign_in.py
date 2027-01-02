"""Optional sign-in: nothing but the sign-in page and the program's own files answers without a session."""

import json
import os
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest
from lxml import html

from ownmail import web
from ownmail.mcp_passkeys import SESSION_IDLE, SESSION_LIFETIME, SESSION_USE_INTERVAL, PasskeyStore, Refused
from ownmail.web_sign_in import SESSION_COOKIE, SignIn
from tests.conftest import create_test_app, mock_archive_db
from tests.test_mcp_passkeys import HOST, ORIGIN, Authenticator

NAVIGATION = {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
SAMPLE_VALUES = {"email_id": "msg1", "index": 0, "name": "a.txt", "filename": "favicon.ico", "action": "sign-in"}
# Written out here so that opening another route to strangers takes a deliberate change to this test.
OPEN_RULES = {
    "/static/<path:filename>",
    "/favicon.ico",
    "/manifest.webmanifest",
    "/passkey",
    "/passkey/<any('enroll', 'sign-in'):action>/options",
    "/passkey/<any('enroll', 'sign-in'):action>",
}


class Browser:
    """Send requests as the sign-in page does."""

    def __init__(self, app):
        self.client = app.test_client(csrf=False)

    def request(self, method, path, headers=NAVIGATION, **kwargs):
        return self.client.open(path, method=method, base_url=ORIGIN, headers=headers, **kwargs)

    def page(self, path="/passkey"):
        response = self.request("GET", path)
        assert response.status_code == 200
        return json.loads(html.fromstring(response.text).xpath("//main/@data-reader")[0])

    def post(self, path, data=None, **headers):
        sent = {"Origin": ORIGIN, "X-CSRF-Token": self.page()["csrf"], **headers}
        return self.request("POST", path, {name: value for name, value in sent.items() if value is not None}, json=data)

    def ceremony(self, action, answer, **data):
        options = self.post(f"/passkey/{action}/options", data)
        assert options.status_code == 200, options.text
        return self.post(f"/passkey/{action}", {**data, "credential": answer(options.json)})

    def sign_in(self, device, **changes):
        return self.ceremony("sign-in", lambda options: device.authenticate(options, **changes))

    @property
    def session(self):
        cookie = self.client.get_cookie(SESSION_COOKIE, domain=HOST)
        return cookie and cookie.value

    @session.setter
    def session(self, token):
        self.client.set_cookie(SESSION_COOKIE, token, domain=HOST, secure=True)

    def signed_in(self):
        """Whether the server shows this browser its mail."""
        response = self.request("GET", "/trash")
        assert response.status_code in (200, 303)
        return response.status_code == 200


@pytest.fixture
def store(tmp_path):
    return PasskeyStore(tmp_path, {})


@pytest.fixture
def archive(tmp_path):
    archive = MagicMock(archive_dir=tmp_path)
    archive.search.return_value = []
    archive.auto_expire_trash.return_value = 0
    archive.db = mock_archive_db(get_trashed_emails=[])
    return archive


@pytest.fixture
def make_app(archive, tmp_path):
    """Create the app and its passkey store again, as a restart does."""
    return lambda host=HOST: create_test_app(archive, sign_in=SignIn(host, PasskeyStore(tmp_path, {})))


@pytest.fixture
def app(make_app):
    return make_app()


@pytest.fixture
def device(app, store):
    """A device whose passkey was created through the reader."""
    device = Authenticator()
    token = store.issue(HOST, "Phone").partition("#enroll=")[2]
    browser = Browser(app)
    assert browser.ceremony("enroll", device.register, token=token).status_code == 200
    # The link is used up, and creating a passkey opens no session.
    assert browser.post("/passkey/enroll/options", {"token": token}).status_code == 403
    assert not browser.signed_in()
    return device


@pytest.fixture
def browser(app, device):
    browser = Browser(app)
    assert browser.sign_in(device).status_code == 200
    assert browser.signed_in()
    return browser


def advance(monkeypatch, seconds):
    now = time.time()
    monkeypatch.setattr("ownmail.mcp_passkeys.time.time", lambda: now + seconds)


def test_only_the_sign_in_page_and_assets_answer_strangers(app, device, archive):
    stranger = Browser(app)
    archive.reset_mock()
    refused = {}
    with app.test_request_context(base_url=ORIGIN) as context:
        for rule in app.url_map.iter_rules():
            if rule.rule not in OPEN_RULES:
                path = context.url_adapter.build(
                    rule.endpoint,
                    {name: SAMPLE_VALUES[name] for name in rule.arguments},
                    method=next(iter(rule.methods)),
                )
                refused[path] = rule.methods
    assert len(refused) > 20
    refused |= {"/missing": {"GET", "POST"}, "/static": {"GET"}, "/passkey/": {"GET"}, "//passkey": {"GET"}}
    for path, methods in refused.items():
        for method in methods:
            for headers in ({}, NAVIGATION, {"Accept": "text/html"}, {"Origin": ORIGIN}):
                response = stranger.request(method, path, headers)
                assert response.status_code == (401 if headers.keys() <= {"Origin"} else 303), (method, path)
                assert response.headers["Cache-Control"] == "no-store"
    assert archive.mock_calls == []


def test_open_rules_exist(app):
    assert OPEN_RULES <= {rule.rule for rule in app.url_map.iter_rules()}


@pytest.mark.parametrize("path", ["/static/downloads.js", "/favicon.ico", "/manifest.webmanifest"])
def test_assets_answer_strangers(app, path):
    assert Browser(app).request("GET", path).status_code == 200


def test_without_sign_in_nothing_changes(archive):
    app = create_test_app(archive)
    assert not any(rule.rule.startswith("/passkey") for rule in app.url_map.iter_rules())
    response = app.test_client().get("/settings")
    assert response.status_code == 200 and "Sign out" not in response.text


def test_open_page_recovers_from_the_earlier_csrf_cookie(browser, archive):
    """A page from before an upgrade gets a new token and cookie, as its scripts ask for after a rejection."""
    archive.trash_email.return_value = True
    browser.client.delete_cookie("__Host-ownmail_csrf", domain=HOST)
    browser.client.set_cookie("ownmail_csrf", "A" * 43, domain=HOST, secure=True)
    headers = {"Origin": ORIGIN, "X-CSRF-Token": "from before the upgrade"}
    rejected = browser.request("POST", "/trash/msg1", headers)
    assert (rejected.status_code, rejected.headers["X-CSRF-Rejected"]) == (403, "token")
    headers["X-CSRF-Token"] = browser.request("GET", "/csrf-token").json["token"]
    assert browser.request("POST", "/trash/msg1", headers).status_code == 204


def test_sign_in_returns_to_the_page_asked_for(app, device):
    browser = Browser(app)
    for path in ("/search?q=a%26b+c&page=2", "/search?q=a%5Cb", "/search?q=%ED%95%9C%25", "/trash", "/a%3Fb%20%5C"):
        response = browser.request("GET", path)
        assert response.status_code == 303 and response.location.startswith("/passkey?next=")
        assert browser.page(response.location)["next"] == path
    # Repeating a form after sign-in would need its contents, so nothing points back to it.
    assert browser.request("POST", "/empty-trash").location == "/passkey"
    signed_in = browser.sign_in(device)
    (cookie,) = [value for value in signed_in.headers.getlist("Set-Cookie") if value.startswith(SESSION_COOKIE)]
    assert set(cookie.split("; ")[1:]) >= {"Secure", "HttpOnly", "Path=/", "SameSite=Strict"}
    assert "Domain" not in cookie
    assert browser.request("GET", "/search?q=a").headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize(
    "target", ["//evil.example", "https://evil.example/", "/\\evil.example", "/\t/evil.example", ""]
)
def test_sign_in_leads_only_to_this_site(app, device, target):
    response = app.test_client().get("/passkey", query_string={"next": target}, base_url=ORIGIN)
    assert json.loads(html.fromstring(response.text).xpath("//main/@data-reader")[0])["next"] == "/"


@pytest.mark.parametrize("change", [{"origin": "https://other.example"}, {"rp": "other.example"}, {"verified": False}])
def test_invalid_answer_opens_no_session(app, device, change):
    browser = Browser(app)
    assert browser.sign_in(device, **change).status_code == 401
    assert browser.session is None
    unknown = Authenticator()
    unknown.handle = device.handle
    assert browser.sign_in(unknown).status_code == 401
    assert browser.session is None


def test_session_survives_a_restart(browser, make_app):
    restarted = Browser(make_app())
    restarted.session = browser.session
    assert restarted.signed_in()


def test_session_is_stored_only_as_a_digest(browser, store):
    assert browser.session.encode() not in store.path.read_bytes()


def test_session_belongs_to_one_address(browser, make_app, store):
    store.issue("other.example", "Phone")
    client = make_app("other.example").test_client()
    client.set_cookie(SESSION_COOKIE, browser.session, domain="other.example", secure=True)
    assert client.get("/", base_url="https://other.example").status_code == 401


def test_sign_out_ends_the_session_on_the_server(browser):
    token = browser.session
    page = html.fromstring(browser.request("GET", "/settings").text)
    (csrf,) = page.xpath('//form[@action="/passkey/sign-out"]/input[@name="csrf_token"]/@value')
    response = browser.request("POST", "/passkey/sign-out", {**NAVIGATION, "Origin": ORIGIN}, data={"csrf_token": csrf})
    assert (response.status_code, response.location) == (303, "/passkey")
    assert browser.session is None
    browser.session = token
    assert not browser.signed_in()


def test_signing_in_again_ends_the_previous_session(browser, device):
    token = browser.session
    assert browser.sign_in(device).status_code == 200
    assert browser.session != token and browser.signed_in()
    browser.session = token
    assert not browser.signed_in()


@pytest.mark.parametrize(
    "remove", [lambda store: store.remove(store.list_keys()[0]["id"]), lambda store: store.reset()]
)
def test_removing_the_passkey_ends_its_sessions(browser, store, remove):
    remove(store)
    assert not browser.signed_in()


def test_unused_session_expires(browser, monkeypatch):
    advance(monkeypatch, SESSION_IDLE - 60)
    assert browser.signed_in()
    advance(monkeypatch, SESSION_IDLE)
    assert not browser.signed_in()


def test_session_in_use_expires_after_its_lifetime(browser, store, monkeypatch):
    start = time.time()
    for elapsed in range(0, SESSION_LIFETIME, SESSION_IDLE // 2):
        monkeypatch.setattr("ownmail.mcp_passkeys.time.time", lambda now=start + elapsed: now)
        assert browser.signed_in(), elapsed
    monkeypatch.setattr("ownmail.mcp_passkeys.time.time", lambda: start + SESSION_LIFETIME)
    assert not browser.signed_in()
    # The next sign-in clears expired sessions away.
    store.start_session(store.list_keys()[0]["id"], None)
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM sessions").fetchone()[0] == 1


def test_browsing_writes_to_the_store_once_an_hour(browser, store, monkeypatch):
    before = store.path.read_bytes()
    advance(monkeypatch, SESSION_USE_INTERVAL - 60)
    assert browser.signed_in()
    assert store.path.read_bytes() == before
    advance(monkeypatch, SESSION_USE_INTERVAL)
    assert browser.signed_in()
    assert store.path.read_bytes() != before


def test_passkey_removed_during_sign_in_opens_no_session(browser, store):
    key = store.list_keys()[0]["id"]
    store.remove(key)
    with pytest.raises(Refused):
        store.start_session(key, None)


@pytest.mark.parametrize("token", ["", "x", "x" * 43, "é" * 43])
def test_made_up_session_is_refused(app, device, token):
    browser = Browser(app)
    browser.session = token
    assert not browser.signed_in()


def test_missing_store_opens_nothing(browser, store):
    store.path.unlink()
    for path in ("/", "/passkey"):
        response = browser.request("GET", path)
        assert response.status_code == 503 and f"ownmail passkey enroll --host {HOST}" in response.text
    assert browser.request("GET", "/", {}).json["error"].startswith("Cannot open the passkey store")


def test_page_names_the_enroll_command_until_the_address_has_a_passkey(app, store):
    store.issue("other.example", "Phone")
    response = Browser(app).request("GET", "/passkey")
    assert response.status_code == 403 and f"ownmail passkey enroll --host {HOST}" in response.text


def test_store_from_before_web_sessions_is_only_read_until_a_sign_in(app, device, store):
    with sqlite3.connect(store.path) as db:
        db.execute("DROP TABLE IF EXISTS sessions")
    before = store.path.read_bytes()
    store.path.chmod(0o400)
    assert [key["label"] for key in store.list_keys()] == ["Phone"]
    browser = Browser(app)
    browser.session = "x" * 43
    assert not browser.signed_in()
    assert store.path.read_bytes() == before
    store.path.chmod(0o600)
    assert browser.sign_in(device).status_code == 200 and browser.signed_in()
    with sqlite3.connect(store.path) as db:
        # Earlier releases open only this version, so going back to one keeps the passkeys usable.
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2


@pytest.mark.parametrize("path", ["/passkey/sign-in/options", "/passkey/sign-in", "/passkey/sign-out"])
@pytest.mark.parametrize(
    "headers, reason",
    [({"X-CSRF-Token": None}, "token"), ({"X-CSRF-Token": "guess"}, "token"), ({"Origin": "https://evil.example"}, "origin"),
     ({"Origin": f"http://{HOST}"}, "origin"), ({"Origin": None}, "origin")],
)  # fmt: skip
def test_other_sites_cannot_sign_in_or_out(browser, path, headers, reason):
    response = browser.post(path, {}, **headers)
    assert response.status_code == 403 and response.headers["X-CSRF-Rejected"] == reason
    assert browser.signed_in()


@pytest.mark.parametrize("path", ["/", "/passkey", "/static/favicon.ico"])
@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "other.example"])
def test_every_other_address_is_refused(browser, path, host):
    assert browser.request("GET", path, {"Host": host}).status_code == 400


@pytest.mark.parametrize(
    "body, content_type, status",
    [(b"{}", "text/plain", 415), (b"", "application/json", 400), (b"[]", "application/json", 400),
     (b"{", "application/json", 400), (b"[" * 60000, "application/json", 400), (b" " * 65537, "application/json", 413)],
)  # fmt: skip
def test_sign_in_reads_only_small_json_objects(app, device, body, content_type, status):
    browser = Browser(app)
    headers = {"Origin": ORIGIN, "X-CSRF-Token": browser.page()["csrf"]}
    response = browser.request("POST", "/passkey/sign-in", headers, data=body, content_type=content_type)
    assert response.status_code == status


@pytest.fixture
def run_parts(monkeypatch, archive):
    sanitizer = Mock(available=True)
    monkeypatch.setattr("ownmail.sanitizer.HtmlSanitizer", Mock(return_value=sanitizer))
    monkeypatch.setattr(
        "ownmail.web.Flask.run", Mock(side_effect=AssertionError("must not use the development server"))
    )
    timer = Mock()
    monkeypatch.setattr("ownmail.web.threading.Timer", timer)
    return archive, timer


@pytest.mark.parametrize(
    "options, message",
    [({"host": "0.0.0.0"}, "loopback --host"), ({"debug": True}, "--debug"), ({"reload": True}, "--reload"),
     ({"allowed_hosts": ["mail.example"]}, "allowed hosts"), ({"allowed_origins": [ORIGIN]}, "allowed hosts")],
)  # fmt: skip
def test_server_refuses_settings_that_weaken_sign_in(run_parts, store, capsys, options, message):
    sign_in = SignIn(HOST, store)
    sign_in.serve = Mock(side_effect=AssertionError("must not serve"))
    with pytest.raises(SystemExit) as stopped:
        web.run_server(run_parts[0], sign_in=sign_in, **options)
    assert stopped.value.code == 1 and message in capsys.readouterr().out


def test_server_requires_sign_in_and_opens_its_address(run_parts, store, capsys):
    archive, timer = run_parts
    store.issue(HOST, "Phone")
    sign_in = SignIn(HOST, store)

    def serve(app, host, port):
        assert (host, port) == ("127.0.0.1", 8080)
        assert app.test_client().get("/", base_url=ORIGIN).status_code == 401

    sign_in.serve = Mock(side_effect=serve)
    web.run_server(archive, sign_in=sign_in)
    sign_in.serve.assert_called_once()
    assert f"Passkey sign-in required at {ORIGIN}" in capsys.readouterr().out
    opened = Mock()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("ownmail.web.webbrowser.open", opened)
        timer.call_args.args[1]()
    opened.assert_called_once_with(ORIGIN)


@pytest.mark.skipif(os.name == "nt", reason="Exercises POSIX SIGTERM")
def test_serve_command_requires_sign_in_until_it_is_stopped(tmp_path):
    PasskeyStore(tmp_path, {}).issue(HOST, "Phone")
    (tmp_path / "config.yaml").write_text(f"archive_root: .\nweb:\n  sign_in_host: {HOST}\n")
    script = (
        "from unittest.mock import Mock; from ownmail import cli, sanitizer; "
        "sanitizer.HtmlSanitizer = lambda **_: Mock(available=True); cli.main()"
    )
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = subprocess.Popen(
        [sys.executable, "-c", script, "serve", "--port", str(port), "--no-browser"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(Path(web.__file__).parents[1])},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    def get(path="/", host=HOST, method="GET", **headers):
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request(method, path, headers={"Host": host, **headers})
            response = connection.getresponse()
            return response, response.read().decode()
        finally:
            connection.close()

    try:
        deadline = time.monotonic() + 20
        while True:
            try:
                response, _ = get()
                break
            except ConnectionRefusedError:
                assert server.poll() is None and time.monotonic() < deadline
                time.sleep(0.05)
        assert response.status == 401 and "Server" not in response.headers
        assert get(host="127.0.0.1")[0].status == 400
        assert get(host="127.0.0.1", **{"X-Forwarded-Host": HOST, "Forwarded": f"host={HOST}"})[0].status == 400
        response, page = get("/passkey")
        assert response.status == 200 and "Sign in with passkey" in page
        assert re.search(
            "^__Host-ownmail_csrf=[^;]+; Secure; HttpOnly; Path=/; SameSite=Strict$", response.headers["Set-Cookie"]
        )
        # Only the proxy's HTTPS origin is the reader's own, although the proxy sends plain HTTP.
        for scheme, reason in (("http", "origin"), ("https", "token")):
            response, _ = get("/passkey/sign-in", method="POST", Origin=f"{scheme}://{HOST}")
            assert (response.status, response.headers["X-CSRF-Rejected"]) == (403, reason)
        server.send_signal(signal.SIGTERM)
        output, _ = server.communicate(timeout=15)
        assert server.returncode == 0, output
        assert "Traceback" not in output
    finally:
        if server.poll() is None:
            server.kill()
            server.communicate()


@pytest.fixture
def serve_command(tmp_path, monkeypatch):
    """Run ownmail serve with some web settings, and return what reaches the server."""
    from ownmail.cli import main

    def run(settings, *options):
        (tmp_path / "config.yaml").write_text(json.dumps({"archive_root": ".", "web": settings}))
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(sys, "argv", ["ownmail", "serve", *options])
        run_server = Mock()
        monkeypatch.setattr("ownmail.web.run_server", run_server)
        try:
            main()
        except SystemExit as stopped:
            assert stopped.code == 1
            run_server.assert_not_called()
            return None
        return run_server.call_args.kwargs["sign_in"]

    return run


@pytest.mark.parametrize(
    "settings, options, host",
    [({"sign_in_host": HOST}, (), HOST), ({}, ("--sign-in-host", HOST), HOST),
     ({"sign_in_host": ""}, ("--sign-in-host", "other.example"), "other.example")],
)  # fmt: skip
def test_serve_takes_the_sign_in_address(serve_command, tmp_path, settings, options, host):
    sign_in = serve_command(settings, *options)
    assert sign_in.host == host and sign_in.store.path.parent.samefile(tmp_path)


def test_serve_without_the_setting_has_no_sign_in(serve_command, capsys):
    assert serve_command({}) is None
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    "settings, options",
    [({"sign_in_host": value}, ()) for value in (None, "", False, 0, [HOST], ORIGIN, "127.0.0.1", "localhost")]
    + [({}, ("--sign-in-host", "")), ({"sign_in_host": HOST}, ("--sign-in-host", ""))],
)
def test_serve_stops_at_an_unusable_sign_in_address(serve_command, capsys, settings, options):
    assert serve_command(settings, *options) is None
    assert "Invalid sign-in host" in capsys.readouterr().err


@pytest.mark.parametrize("missing", ["waitress", "webauthn"])
def test_serve_without_the_extra_prints_the_install_command(serve_command, capsys, monkeypatch, missing):
    for name in list(sys.modules):
        if name.partition(".")[0] == missing:
            monkeypatch.setitem(sys.modules, name, None)
    for name in ("ownmail.web_sign_in", "ownmail.passkey_ceremony"):
        monkeypatch.delitem(sys.modules, name, raising=False)
        monkeypatch.delattr(name, raising=False)
    assert serve_command({"sign_in_host": HOST}) is None
    assert "pip install 'ownmail[sign-in]'" in capsys.readouterr().err
