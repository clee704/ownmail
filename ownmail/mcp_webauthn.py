"""WebAuthn enrollment, sign-in and OAuth approval for the MCP server."""

import html
import json
import secrets
import time
from hashlib import sha256
from pathlib import Path

import webauthn
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse
from webauthn.helpers import (
    bytes_to_base64url,
    options_to_json_dict,
    parse_authentication_credential_json,
    parse_client_data_json,
    parse_registration_credential_json,
)
from webauthn.helpers.structs import AuthenticatorSelectionCriteria, ResidentKeyRequirement, UserVerificationRequirement

from ownmail.mcp_oauth import OAuthProvider
from ownmail.mcp_passkeys import PasskeyStore, Refused, StoreUnavailable, passkey_host, token_digest
from ownmail.mcp_state import SignedState

COOKIE = "__Host-ownmail_ceremony"
LIFETIME = 300
MAX_BODY = 65536
REQUIRED = UserVerificationRequirement.REQUIRED
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def _error(status: int) -> JSONResponse:
    return JSONResponse({"error": "Request refused."}, status_code=status, headers=HEADERS)


class StoreGuard:
    """Refuse every request while auth state is unavailable, unless a loopback-only server never had any."""

    def __init__(self, app, store: PasskeyStore, required: bool):
        self.app = app
        self.store = store
        self.required = required

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            self.required = self.required or self.store.present()
            try:
                if self.required or scope["path"].startswith("/passkey"):
                    with self.store.connect():
                        pass
                await self.app(scope, receive, send)
            except StoreUnavailable:
                await _error(503)(scope, receive, send)
            return
        await self.app(scope, receive, send)


class PasskeyRoutes:
    """Serve the passkey pages; oauth adds the approval step of a public server."""

    def __init__(self, store: PasskeyStore, oauth: OAuthProvider | None):
        self.store = store
        self.oauth = oauth
        self.state = SignedState()
        self.used: dict[str, float] = {}

    def mount(self, app) -> None:
        app.add_middleware(StoreGuard, store=self.store, required=self.oauth is not None or self.store.present())
        app.add_route("/passkey", self.handle, methods=["GET"])
        actions = ["enroll", "sign-in"]
        if self.oauth:
            actions.append("approve")
            app.add_route("/passkey/approve", self.handle, methods=["GET"])
        for action in actions:
            app.add_route(f"/passkey/{action}/options", self.handle, methods=["POST"])
            app.add_route(f"/passkey/{action}", self.handle, methods=["POST"])

    async def handle(self, request: Request):
        try:
            if len(request.headers.getlist("host")) != 1:
                return _error(403)
            host = passkey_host(request.headers["host"])
        except ValueError:
            return _error(403)
        if self.oauth and host != self.oauth.host:
            return _error(403)
        path = request.url.path
        try:
            if request.method in ("GET", "HEAD"):
                if path == "/passkey/approve":
                    return self.approval_page(request.query_params.get("request"))
                if not self.store.known_host(host):
                    return _error(403)
                return _page()
            if request.headers.getlist("origin") != [f"https://{host}"]:
                return _error(403)
            if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
                return _error(415)
            length = request.headers.get("content-length", "")
            if not length.isascii() or not length.isdigit():
                return _error(411)
            if len(length) > 5 or int(length) > MAX_BODY:
                return _error(413)
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > MAX_BODY:
                    return _error(413)
                body.extend(chunk)
            try:
                data = json.loads(body)
            except (ValueError, RecursionError):
                return _error(400)
            if not isinstance(data, dict):
                return _error(400)
            action = path.removeprefix("/passkey/").removesuffix("/options")
            if path.endswith("/options"):
                return self.begin(host, action, data)
            return self.finish(host, action, data, self.state.read(action, request.cookies.get(COOKIE)))
        except StoreUnavailable:
            return _error(503)
        except Refused:
            return _error(403)

    def approval_page(self, request: str | None):
        try:
            approval = self.oauth.describe(request)
        except Refused:
            message = "This approval request has expired or is not valid. Connect again from your app."
            return PlainTextResponse(message, status_code=400, headers=HEADERS)
        if not any(key["host"] == self.oauth.host for key in self.store.list_keys()):
            message = "No passkey is enrolled. Run ownmail mcp passkey enroll on the host, then connect again."
            return PlainTextResponse(message, status_code=403, headers=HEADERS)
        return _page(approval)

    def subject(self, action: str, data: dict) -> str | None:
        """Identify what the owner is confirming, so an answer cannot be used for anything else."""
        if action == "enroll":
            return token_digest(data.get("token")).hex()
        if action == "approve":
            self.oauth.pending(data.get("request"))
            return sha256(data["request"].encode("ascii")).hexdigest()
        return None

    def begin(self, host: str, action: str, data: dict):
        rp_id = host.partition(":")[0]
        subject = self.subject(action, data)
        handle = None
        if action == "enroll":
            label = self.store.enrollment(host, bytes.fromhex(subject))
            handle = secrets.token_bytes(32)
            options = webauthn.generate_registration_options(
                rp_id=rp_id,
                rp_name="ownmail",
                user_id=handle,
                user_name=label,
                authenticator_selection=AuthenticatorSelectionCriteria(
                    resident_key=ResidentKeyRequirement.REQUIRED,
                    require_resident_key=True,
                    user_verification=REQUIRED,
                ),
            )
        else:
            if not self.store.known_host(host):
                raise Refused
            options = webauthn.generate_authentication_options(rp_id=rp_id, user_verification=REQUIRED)
        ceremony = {
            "host": host,
            "challenge": bytes_to_base64url(options.challenge),
            "subject": subject,
            "handle": handle and bytes_to_base64url(handle),
        }
        response = JSONResponse(options_to_json_dict(options), headers=HEADERS)
        response.set_cookie(
            COOKIE,
            self.state.issue(action, LIFETIME, ceremony),
            secure=True,
            httponly=True,
            samesite="strict",
            max_age=LIFETIME,
        )
        return response

    def consume(self, challenge: str) -> None:
        """Accept each challenge once.

        Callers must first name an enrolled passkey, so strangers cannot fill this table.
        """
        now = time.monotonic()
        self.used = {known: expires for known, expires in self.used.items() if expires > now}
        if challenge in self.used:
            raise Refused
        self.used[challenge] = now + LIFETIME

    def finish(self, host: str, action: str, data: dict, ceremony: dict | None):
        if not ceremony or ceremony["host"] != host:
            return _error(400 if action == "enroll" else 401)
        if self.subject(action, data) != ceremony["subject"]:
            raise Refused
        expected = {
            "expected_origin": f"https://{host}",
            "expected_rp_id": host.partition(":")[0],
            "expected_challenge": webauthn.base64url_to_bytes(ceremony["challenge"]),
            "require_user_verification": True,
        }
        if action == "enroll":
            try:
                credential = parse_registration_credential_json(data.get("credential"))
                if parse_client_data_json(credential.response.client_data_json).cross_origin:
                    return _error(400)
                registration = webauthn.verify_registration_response(credential=credential, **expected)
                if registration.credential_id != credential.raw_id:
                    return _error(400)
            except Exception:
                # The verifier also raises decoder and cryptography errors on malformed input.
                return _error(400)
            handle = webauthn.base64url_to_bytes(ceremony["handle"])
            self.store.register(host, bytes.fromhex(ceremony["subject"]), handle, registration)
        else:
            try:
                assertion = parse_authentication_credential_json(data.get("credential"))
                if parse_client_data_json(assertion.response.client_data_json).cross_origin:
                    return _error(401)
                key = self.store.credential(host, assertion.raw_id, assertion.response.user_handle)
                self.consume(ceremony["challenge"])
                verified = webauthn.verify_authentication_response(
                    credential=assertion,
                    credential_public_key=key["public_key"],
                    credential_current_sign_count=key["sign_count"],
                    **expected,
                )
                self.store.record_use(key, verified.new_sign_count)
            except StoreUnavailable:
                raise
            except Exception:
                return _error(401)
            if action == "approve":
                return JSONResponse({"redirect": self.oauth.approve(data["request"])}, headers=HEADERS)
        return JSONResponse({"ok": True}, headers=HEADERS)


def _page(approval: dict | None = None) -> HTMLResponse:
    nonce = secrets.token_urlsafe(24)
    page = Path(__file__).with_name("templates").joinpath("mcp_passkey.html").read_text(encoding="utf-8")
    policy = f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    page = page.replace("{{ nonce }}", nonce).replace("{{ approval }}", html.escape(json.dumps(approval)))
    return HTMLResponse(page, headers={**HEADERS, "Content-Security-Policy": policy})
