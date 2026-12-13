"""WebAuthn enrollment and sign-in for the MCP server."""

import json
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

import webauthn
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from webauthn.helpers import (
    options_to_json_dict,
    parse_authentication_credential_json,
    parse_client_data_json,
    parse_registration_credential_json,
)
from webauthn.helpers.structs import AuthenticatorSelectionCriteria, ResidentKeyRequirement, UserVerificationRequirement

from ownmail.mcp_passkeys import PasskeyStore, Refused, StoreUnavailable, passkey_host, token_digest

COOKIE = "__Host-ownmail_ceremony"
LIFETIME = 300
MAX_BODY = 65536
REQUIRED = UserVerificationRequirement.REQUIRED
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def _error(status: int) -> JSONResponse:
    return JSONResponse({"error": "Request refused."}, status_code=status, headers=HEADERS)


class StoreGuard:
    """Allow existing loopback-only installations to run without initializing auth state."""

    def __init__(self, app, store: PasskeyStore):
        self.app = app
        self.store = store
        self.required = False

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            try:
                if not self.required:
                    try:
                        self.store.path.lstat()
                    except FileNotFoundError:
                        pass
                    else:
                        self.required = True
                if self.required or scope["path"].startswith("/passkey"):
                    self.store.check()
            except (StoreUnavailable, OSError):
                await _error(503)(scope, receive, send)
                return
        await self.app(scope, receive, send)


@dataclass
class Ceremony:
    host: str
    challenge: bytes
    expires: float
    enrollment: bytes | None
    handle: bytes | None


class PasskeyRoutes:
    def __init__(self, store: PasskeyStore):
        self.store = store
        self.pending: dict[str, Ceremony] = {}

    def mount(self, app) -> None:
        app.add_middleware(StoreGuard, store=self.store)
        app.add_route("/passkey", self.handle, methods=["GET"])
        for path in ("enroll", "sign-in"):
            app.add_route(f"/passkey/{path}/options", self.handle, methods=["POST"])
            app.add_route(f"/passkey/{path}", self.handle, methods=["POST"])

    async def handle(self, request: Request):
        try:
            if len(request.headers.getlist("host")) != 1:
                return _error(403)
            host = passkey_host(request.headers["host"])
        except ValueError:
            return _error(403)
        try:
            if request.method in ("GET", "HEAD"):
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
            path = request.url.path
            enroll = path.startswith("/passkey/enroll")
            if path.endswith("/options"):
                return self.begin(host, enroll, data)
            pending = self.pending.pop(request.cookies.get(COOKIE, ""), None)
            return self.finish(host, enroll, data, pending)
        except StoreUnavailable:
            return _error(503)
        except Refused:
            return _error(403)

    def begin(self, host: str, enroll: bool, data: dict):
        rp_id = host.partition(":")[0]
        digest = handle = None
        if enroll:
            digest = token_digest(data.get("token"))
            label = self.store.enrollment(host, digest)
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
        if len(self.pending) >= 100:
            del self.pending[next(iter(self.pending))]
        identifier = secrets.token_urlsafe(32)
        self.pending[identifier] = Ceremony(host, options.challenge, time.monotonic() + LIFETIME, digest, handle)
        response = JSONResponse(options_to_json_dict(options), headers=HEADERS)
        response.set_cookie(COOKIE, identifier, secure=True, httponly=True, samesite="strict", max_age=LIFETIME)
        return response

    def finish(self, host: str, enroll: bool, data: dict, pending: Ceremony | None):
        if not pending or pending.host != host or pending.expires <= time.monotonic():
            return _error(400 if enroll else 401)
        if enroll != (pending.enrollment is not None):
            raise Refused
        expected = {
            "expected_origin": f"https://{host}",
            "expected_rp_id": host.partition(":")[0],
            "expected_challenge": pending.challenge,
            "require_user_verification": True,
        }
        if enroll:
            digest = token_digest(data.get("token"))
            if digest != pending.enrollment:
                raise Refused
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
            self.store.register(host, digest, pending.handle, registration)
        else:
            try:
                assertion = parse_authentication_credential_json(data.get("credential"))
                if parse_client_data_json(assertion.response.client_data_json).cross_origin:
                    return _error(401)
                key = self.store.credential(host, assertion.raw_id, assertion.response.user_handle)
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
        return JSONResponse({"ok": True}, headers=HEADERS)


def _page() -> HTMLResponse:
    nonce = secrets.token_urlsafe(24)
    page = Path(__file__).with_name("templates").joinpath("mcp_passkey.html").read_text(encoding="utf-8")
    policy = f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    return HTMLResponse(page.replace("{{ nonce }}", nonce), headers={**HEADERS, "Content-Security-Policy": policy})
