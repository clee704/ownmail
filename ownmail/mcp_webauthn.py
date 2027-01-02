"""WebAuthn enrollment, sign-in and OAuth approval for the MCP server."""

from hashlib import sha256

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse

from ownmail.mcp_oauth import OAuthProvider
from ownmail.mcp_passkeys import PasskeyStore, Refused, StoreUnavailable, Unconfirmed, passkey_host, token_digest
from ownmail.passkey_ceremony import (
    COOKIE,
    HEADERS,
    LIFETIME,
    MAX_BODY,
    CeremonyFailed,
    PasskeyCeremony,
    json_object,
    passkey_page,
)


def _error(status: int) -> JSONResponse:
    return JSONResponse({"error": "Request refused."}, status_code=status, headers=HEADERS)


class StoreGuard:
    """Refuse requests while auth state is unavailable, unless a loopback-only server never had any.

    A public server's handlers open the store themselves when they need it, so a request that does not need it is
    answered even while the store is locked. A loopback server has no such handler in front of its tools, so the
    guard opens the store for it.
    """

    def __init__(self, app, store: PasskeyStore, public: bool, required: bool):
        self.app = app
        self.store = store
        self.public = public
        self.required = required

    def check(self, path: str) -> None:
        present = self.store.present()
        self.required = self.required or present
        if self.public:
            if not present:
                raise StoreUnavailable
        elif self.required or path.startswith("/passkey"):
            with self.store.connect():
                pass

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            try:
                await run_in_threadpool(self.check, scope["path"])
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
        self.ceremony = PasskeyCeremony(store)

    def mount(self, app) -> None:
        public = self.oauth is not None
        app.add_middleware(StoreGuard, store=self.store, public=public, required=public or self.store.present())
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
                    return await run_in_threadpool(self.approval_page, request.query_params.get("request"))
                if not await run_in_threadpool(self.store.known_host, host):
                    return _error(403)
                return _page(None)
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
            data = json_object(bytes(body))
            if data is None:
                return _error(400)
            action = path.removeprefix("/passkey/").removesuffix("/options")
            if path.endswith("/options"):
                return await run_in_threadpool(self.begin, host, action, data)
            return await run_in_threadpool(self.finish, host, action, data, request.cookies.get(COOKIE))
        except StoreUnavailable:
            return _error(503)
        except Unconfirmed:
            return _error(409)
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
        subject = self.subject(action, data)
        if action == "approve":
            self.oauth.require_confirmation(data["request"])
        options, cookie = self.ceremony.begin(host, action, subject)
        response = JSONResponse(options, headers=HEADERS)
        response.set_cookie(COOKIE, cookie, secure=True, httponly=True, samesite="strict", max_age=LIFETIME)
        return response

    def finish(self, host: str, action: str, data: dict, cookie: str | None):
        subject = self.subject(action, data)
        answer = data.get("credential")
        try:
            if action == "enroll":
                self.ceremony.enroll(host, subject, answer, cookie)
            else:
                self.ceremony.verify(host, action, subject, answer, cookie)
        except CeremonyFailed:
            return _error(400 if action == "enroll" else 401)
        if action == "approve":
            return JSONResponse({"redirect": self.oauth.approve(data["request"])}, headers=HEADERS)
        return JSONResponse({"ok": True}, headers=HEADERS)


def _page(approval: dict | None) -> HTMLResponse:
    page, headers = passkey_page(approval=approval)
    return HTMLResponse(page, headers=headers)
