"""Drive the MCP passkey routes with a disposable ES256 authenticator."""

import json
import os
import re
import secrets
import stat
import sys
from base64 import urlsafe_b64encode
from hashlib import sha256

import cbor2
import pytest
import webauthn
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.testclient import TestClient

from ownmail import cli, json_reads, mcp_passkeys, mcp_server
from ownmail.mcp_passkeys import PasskeyStore, Refused
from tests.test_mcp_server import run_mcp

HOST = "mail.example"
ORIGIN = f"https://{HOST}"
COOKIE = "__Host-ownmail_ceremony"


def b64(data):
    return urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


class Authenticator:
    """Create WebAuthn wire responses without access to any device or keychain."""

    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.credential_id = secrets.token_bytes(32)

    def credential(self, response):
        identifier = b64(self.credential_id)
        return {"id": identifier, "rawId": identifier, "type": "public-key", "response": response}

    def register(self, options, *, origin=ORIGIN, rp=HOST, verified=True, counter=0):
        self.handle = options["user"]["id"]
        client = json.dumps({"type": "webauthn.create", "challenge": options["challenge"], "origin": origin}).encode()
        point = self.key.public_key().public_numbers()
        cose_key = {1: 2, 3: -7, -1: 1, -2: point.x.to_bytes(32, "big"), -3: point.y.to_bytes(32, "big")}
        # Registration sets the attested-credential flag and includes the AAGUID, ID and COSE public key.
        data = sha256(rp.encode()).digest() + bytes([0x45 if verified else 0x41]) + counter.to_bytes(4, "big")
        data += bytes(16) + len(self.credential_id).to_bytes(2, "big") + self.credential_id + cbor2.dumps(cose_key)
        attestation = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": data})
        return self.credential({"clientDataJSON": b64(client), "attestationObject": b64(attestation)})

    def authenticate(self, options, *, origin=ORIGIN, rp=HOST, verified=True, counter=0):
        client = json.dumps({"type": "webauthn.get", "challenge": options["challenge"], "origin": origin}).encode()
        data = sha256(rp.encode()).digest() + bytes([5 if verified else 1]) + counter.to_bytes(4, "big")
        signature = self.key.sign(data + sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return self.credential(
            {
                "clientDataJSON": b64(client),
                "authenticatorData": b64(data),
                "signature": b64(signature),
                "userHandle": self.handle,
            }
        )


@pytest.fixture
def issue_link(tmp_path, monkeypatch, capsys):
    def issue(label="Phone"):
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
        status, output = run_mcp(
            monkeypatch,
            capsys,
            "passkey",
            "enroll",
            "--host",
            HOST,
            "--label",
            label,
            global_options=("--archive-root", str(tmp_path)),
        )
        assert status == 0
        return re.search(r"https://mail\.example/passkey\?link=\w+#enroll=([\w-]+)", output)[1]

    return issue


@pytest.fixture
def passkey_client(tmp_path, monkeypatch):
    monkeypatch.setattr(json_reads, "load_config", lambda *_: {})
    app = mcp_server.build_server(None, tmp_path).streamable_http_app(stateless_http=True, json_response=True)
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        yield client


def begin(client, token=None):
    route = "enroll" if token else "sign-in"
    response = client.post(f"/passkey/{route}/options", json={"token": token} if token else {})
    assert response.status_code == 200
    return response.json()


def finish(client, credential, token=None):
    if token:
        return client.post("/passkey/enroll", json={"token": token, "credential": credential})
    return client.post("/passkey/sign-in", json={"credential": credential})


@pytest.fixture
def enrolled(passkey_client, issue_link):
    device = Authenticator()
    token = issue_link()
    registration = device.register(begin(passkey_client, token))
    assert finish(passkey_client, registration, token).status_code == 200
    return device


def test_discoverable_passkeys_require_verification_and_have_distinct_handles(passkey_client, issue_link):
    token = issue_link()
    registration = begin(passkey_client, token)
    assert registration["rp"]["id"] == HOST
    assert registration["user"]["name"] == "Phone"
    assert registration["authenticatorSelection"]["residentKey"] == "required"
    assert registration["authenticatorSelection"]["userVerification"] == "required"
    assert any(alg["alg"] == -7 for alg in registration["pubKeyCredParams"])
    cookie = next(c for c in passkey_client.cookies.jar if c.name == COOKIE)
    assert cookie.secure and cookie.path == "/" and not cookie.domain_specified
    assert cookie.has_nonstandard_attr("HttpOnly") and cookie.get_nonstandard_attr("SameSite").lower() == "strict"
    assert finish(passkey_client, Authenticator().register(registration), token).status_code == 200
    assert begin(passkey_client, issue_link("Tablet"))["user"]["id"] != registration["user"]["id"]
    options = begin(passkey_client)
    assert options["rpId"] == HOST and options["userVerification"] == "required"
    assert not options.get("allowCredentials")


@pytest.mark.parametrize("change", [{"origin": "https://other.example"}, {"rp": "other.example"}, {"verified": False}])
def test_registration_verifies_the_device_response(passkey_client, issue_link, change):
    token = issue_link()
    credential = Authenticator().register(begin(passkey_client, token), **change)
    assert finish(passkey_client, credential, token).status_code == 400


def test_registration_is_bound_to_the_original_link(passkey_client, issue_link):
    token = issue_link()
    credential = Authenticator().register(begin(passkey_client, token))
    other = issue_link("Tablet")
    assert finish(passkey_client, credential, other).status_code == 403


def test_single_use_link_rejects_a_second_pending_registration(passkey_client, issue_link):
    token = issue_link()
    first = Authenticator().register(begin(passkey_client, token))
    first_cookie = passkey_client.cookies[COOKIE]
    second = Authenticator().register(begin(passkey_client, token))
    assert finish(passkey_client, second, token).status_code == 200
    passkey_client.cookies.clear()
    passkey_client.cookies.set(COOKIE, first_cookie)
    assert finish(passkey_client, first, token).status_code == 403
    assert passkey_client.post("/passkey/enroll/options", json={"token": token}).status_code == 403


def test_sign_in_accepts_counterless_passkeys_but_consumes_the_challenge(passkey_client, enrolled):
    credential = enrolled.authenticate(begin(passkey_client))
    cookie = passkey_client.cookies[COOKIE]
    assert finish(passkey_client, credential).status_code == 200
    passkey_client.cookies.clear()
    passkey_client.cookies.set(COOKIE, cookie)
    assert finish(passkey_client, credential).status_code == 401
    assert finish(passkey_client, enrolled.authenticate(begin(passkey_client))).status_code == 200


@pytest.mark.parametrize("change", [{"origin": "https://other.example"}, {"rp": "other.example"}, {"verified": False}])
def test_sign_in_verifies_signed_origin_rp_and_user_verification(passkey_client, enrolled, change):
    credential = enrolled.authenticate(begin(passkey_client), **change)
    assert finish(passkey_client, credential).status_code == 401


def test_sign_in_rejects_an_assertion_from_another_ceremony(passkey_client, enrolled):
    credential = enrolled.authenticate(begin(passkey_client))
    begin(passkey_client)
    assert finish(passkey_client, credential).status_code == 401


def test_sign_in_binds_the_discoverable_credential_to_its_user_handle(passkey_client, enrolled):
    credential = enrolled.authenticate(begin(passkey_client))
    credential["response"]["userHandle"] = b64(secrets.token_bytes(32))
    assert finish(passkey_client, credential).status_code == 401


def test_wrong_signature_consumes_challenge_without_advancing_counter(passkey_client, enrolled):
    options = begin(passkey_client)
    cookie = passkey_client.cookies[COOKIE]
    valid = enrolled.authenticate(options, counter=1)
    other = Authenticator()
    other.credential_id, other.handle = enrolled.credential_id, enrolled.handle
    invalid = other.authenticate(options, counter=1)
    assert finish(passkey_client, invalid).status_code == 401
    passkey_client.cookies.clear()
    passkey_client.cookies.set(COOKIE, cookie)
    assert finish(passkey_client, valid).status_code == 401
    assert finish(passkey_client, enrolled.authenticate(begin(passkey_client), counter=1)).status_code == 200


def test_sign_in_checks_the_counter_at_registration_and_after_use(passkey_client, issue_link):
    token = issue_link()
    device = Authenticator()
    credential = device.register(begin(passkey_client, token), counter=1)
    assert finish(passkey_client, credential, token).status_code == 200
    for count, status in [(1, 401), (2, 200), (2, 401), (0, 401), (3, 200)]:
        assertion = device.authenticate(begin(passkey_client), counter=count)
        assert finish(passkey_client, assertion).status_code == status


def passkey_cli(tmp_path, monkeypatch, capsys, *args):
    return run_mcp(monkeypatch, capsys, "passkey", *args, global_options=("--archive-root", str(tmp_path)))


def test_noninteractive_enrollment_cannot_leak_a_link(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    status, output = passkey_cli(tmp_path, monkeypatch, capsys, "enroll", "--host", HOST, "--label", "Phone")
    assert status == 1 and "terminal" in output and "#enroll" not in output
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "mail.localhost",
        "127.0.0.1",
        "[::1]",
        "a..org",
        "mail.example/path",
        "foo@bar.example",
        "mail.example:70000",
    ],
)
def test_links_need_a_dns_hostname(tmp_path, host):
    store = PasskeyStore(tmp_path, {})
    with pytest.raises(ValueError, match="DNS"):
        store.issue(host, "Phone")
    assert not store.path.exists()


def test_enrollment_uses_the_index_directory_and_only_stores_a_digest(tmp_path, monkeypatch, capsys):
    index_dir = tmp_path / "index #1"
    index_dir.mkdir()
    index = index_dir / "ownmail.db"
    index.write_bytes(b"untouched")
    config = tmp_path / "mail.yml"
    config.write_text(f'archive_root: "{tmp_path / "archive"}"\ndb_dir: "{index_dir}"\n')
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "ownmail",
            "--config",
            str(config),
            "mcp",
            "passkey",
            "enroll",
            "--host",
            "MAIL.example:8443",
            "--label",
            "Phone",
        ],
    )
    cli.main()
    output = capsys.readouterr()
    token = re.search(r"https://mail\.example:8443/passkey\?link=\w+#enroll=([\w-]+)", output.out)[1]
    assert token not in output.err
    store = index_dir / "ownmail-mcp-auth.db"
    assert store.stat().st_mode & 0o777 == 0o600
    assert token.encode() not in store.read_bytes()
    assert sha256(token.encode()).digest() in store.read_bytes()
    assert index.read_bytes() == b"untouched"
    assert not (tmp_path / "archive").exists()


def test_cli_remove_revokes_an_in_flight_sign_in(tmp_path, monkeypatch, capsys, passkey_client, enrolled):
    status, output = passkey_cli(tmp_path, monkeypatch, capsys, "list")
    assert status == 0 and "1\tmail.example\tPhone" in output and "never" in output
    assert finish(passkey_client, enrolled.authenticate(begin(passkey_client))).status_code == 200
    assert "never" not in passkey_cli(tmp_path, monkeypatch, capsys, "list")[1]
    assertion = enrolled.authenticate(begin(passkey_client))
    status, output = passkey_cli(tmp_path, monkeypatch, capsys, "remove", "1")
    assert status == 0 and "stay connected" in output and "ownmail mcp revoke" in output
    assert finish(passkey_client, assertion).status_code == 401
    assert passkey_cli(tmp_path, monkeypatch, capsys, "remove", "1")[0] == 1


def test_cli_reset_needs_confirmation_and_cancels_links(
    tmp_path, monkeypatch, capsys, passkey_client, enrolled, issue_link
):
    token = issue_link("Tablet")
    status, output = passkey_cli(tmp_path, monkeypatch, capsys, "reset")
    assert status == 1 and "--yes" in output
    assert finish(passkey_client, enrolled.authenticate(begin(passkey_client))).status_code == 200
    pending = Authenticator().register(begin(passkey_client, token))
    status, output = passkey_cli(tmp_path, monkeypatch, capsys, "reset", "--yes")
    assert status == 0 and "stay connected" in output and "ownmail mcp revoke" in output
    assert finish(passkey_client, pending, token).status_code == 403
    assert "Phone" not in passkey_cli(tmp_path, monkeypatch, capsys, "list")[1]
    token = issue_link("New")
    assert finish(passkey_client, Authenticator().register(begin(passkey_client, token)), token).status_code == 200
    assert "2\tmail.example\tNew" in passkey_cli(tmp_path, monkeypatch, capsys, "list")[1]


def test_forbidden_host_or_expired_link_cannot_register(passkey_client, issue_link, tmp_path):
    token = issue_link()
    other = {"Host": "other.example", "Origin": "https://other.example"}
    assert passkey_client.post("/passkey/enroll/options", json={"token": token}, headers=other).status_code == 403
    credential = Authenticator().register(begin(passkey_client, token))
    with PasskeyStore(tmp_path, {}).connect() as db:
        db.execute("UPDATE enrollments SET expires = 0")
    assert finish(passkey_client, credential, token).status_code == 403
    assert passkey_client.post("/passkey/enroll/options", json={"token": token}).status_code == 403


def test_counter_update_is_atomic_when_assertions_overlap(tmp_path, enrolled):
    store = PasskeyStore(tmp_path, {})
    key = store.credential(HOST, enrolled.credential_id, webauthn.base64url_to_bytes(enrolled.handle))
    store.record_use(key, 3)
    with pytest.raises(Refused):
        store.record_use(key, 2)
    assert (
        store.credential(HOST, enrolled.credential_id, webauthn.base64url_to_bytes(enrolled.handle))["sign_count"] == 3
    )


def test_mcp_refuses_requests_if_store_becomes_unreadable(tmp_path, passkey_client, issue_link):
    def tools():
        headers = {
            "Origin": "http://localhost:8081",
            "Host": "localhost:8081",
            "Accept": "application/json, text/event-stream",
        }
        return passkey_client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=headers)

    assert tools().status_code == 200
    store = PasskeyStore(tmp_path, {})
    assert not store.path.exists()
    token = issue_link()
    assert tools().status_code == 200
    store.path.write_bytes(b"unreadable")
    assert tools().status_code == 503
    assert passkey_client.post("/passkey/enroll/options", json={"token": token}).status_code == 503
    assert passkey_client.post("/passkey/sign-in/options", json={}).status_code == 503
    store.path.unlink()
    assert tools().status_code == 503
    assert not store.path.exists()


@pytest.mark.parametrize("damage", ["version", "enrollments", "passkeys", "link"])
def test_broken_store_is_never_reinitialized(tmp_path, passkey_client, issue_link, damage, monkeypatch, capsys):
    issue_link()
    store = PasskeyStore(tmp_path, {})
    if damage == "link":
        index = tmp_path / "ownmail.db"
        store.path.rename(index)
        store.path.symlink_to(index)
    else:
        with store.connect() as db:
            db.execute("PRAGMA user_version = 42" if damage == "version" else f"DROP TABLE {damage}")
    before = store.path.read_bytes()
    assert passkey_client.post("/passkey/sign-in/options", json={}).status_code == 503
    status, output = passkey_cli(tmp_path, monkeypatch, capsys, "enroll", "--host", HOST, "--label", "New")
    assert status == 1 and "#enroll=" not in output
    assert before == store.path.read_bytes()


@pytest.mark.parametrize("mode, private", [(0o640, 0o600), (0o602, 0o600), (0o444, 0o400)])
def test_store_open_to_others_is_made_private_with_a_warning(tmp_path, issue_link, capsys, mode, private):
    issue_link()
    store = PasskeyStore(tmp_path, {})
    store.path.chmod(mode)
    assert store.list_keys() == []
    assert stat.S_IMODE(store.path.stat().st_mode) == private
    assert "ownmail mcp revoke" in capsys.readouterr().err
    store.list_keys()
    assert capsys.readouterr().err == ""


def test_store_open_to_others_is_refused_if_another_user_owns_it(
    tmp_path, passkey_client, issue_link, monkeypatch, capsys
):
    issue_link()
    store = PasskeyStore(tmp_path, {})
    store.path.chmod(0o644)
    owner = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: owner + 1)
    assert passkey_client.get("/passkey").status_code == 503
    status, output = passkey_cli(tmp_path, monkeypatch, capsys, "list")
    assert status == 1 and "another user owns it" in output
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o644


@pytest.mark.parametrize("left_by", ["failed enroll", "inspection"])
def test_enroll_finishes_an_empty_store_as_private(tmp_path, monkeypatch, capsys, left_by):
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    enroll = ("enroll", "--host", HOST, "--label", "Phone")
    store = PasskeyStore(tmp_path, {})
    if left_by == "failed enroll":
        with monkeypatch.context() as failing:
            failing.setattr(mcp_passkeys, "SCHEMA", "BEGIN IMMEDIATE; CREATE TABLE passkeys (; COMMIT;")
            assert passkey_cli(tmp_path, monkeypatch, capsys, *enroll)[0] == 1
    else:
        store.path.touch()
        store.path.chmod(0o644)
    assert store.path.exists()
    status, output = passkey_cli(tmp_path, monkeypatch, capsys, *enroll)
    assert status == 0 and "#enroll=" in output
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600


def test_ceremony_page_requires_a_host_chosen_on_the_command_line(passkey_client, issue_link):
    token = issue_link()
    response = passkey_client.get("/passkey")
    assert response.status_code == 200 and token not in response.text
    assert response.headers["Cache-Control"] == "no-store"
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
    assert passkey_client.get("/passkey", headers={"Host": "foreign.example"}).status_code == 403
    assert passkey_client.get("/passkey", headers={"Host": "localhost"}).status_code == 403
    assert passkey_client.post("/mcp", json={}).status_code == 421


@pytest.mark.parametrize(
    ("headers", "body", "status"),
    [
        ({"Origin": "https://other.example"}, b"{}", 403),
        ({"Origin": "http://mail.example"}, b"{}", 403),
        ({"Content-Type": "text/plain"}, b"{}", 415),
        ({}, b"invalid", 400),
        ({}, b"[]", 400),
        ({}, b"x" * 65537, 413),
        ({"Content-Length": "5"}, b"x" * 65537, 413),
        ({"Content-Length": "bad"}, b"{}", 411),
    ],
)
def test_ceremony_posts_require_same_origin_bounded_json(passkey_client, issue_link, headers, body, status):
    issue_link()
    response = passkey_client.post(
        "/passkey/sign-in/options", headers={"Content-Type": "application/json", **headers}, content=body
    )
    assert response.status_code == status and response.headers["Cache-Control"] == "no-store"


def test_store_disappears_before_first_request(tmp_path, issue_link):
    issue_link()
    app = mcp_server.build_server(None, tmp_path).streamable_http_app(stateless_http=True, json_response=True)
    PasskeyStore(tmp_path, {}).path.unlink()
    with TestClient(app, base_url="http://localhost:8081") as client:
        assert client.post("/mcp", json={}).status_code == 503


def test_invalid_index_directory_does_not_initialize_auth(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(json_reads, "load_config", lambda *_: {"db_dir": 1})
    monkeypatch.setattr(mcp_server.MailServer, "run", lambda *_a, **_k: pytest.fail("must not serve"))
    for command in [["serve"], ["passkey", "list"]]:
        monkeypatch.setattr(sys, "argv", ["ownmail", "--archive-root", str(tmp_path), "mcp", *command])
        with pytest.raises(SystemExit) as exit_info:
            cli.main()
        assert exit_info.value.code == 1 and "db_dir" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())
