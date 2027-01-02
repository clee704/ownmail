"""OAuth clients, approvals and tokens for the public MCP server.

The MCP SDK serves the OAuth endpoints and checks PKCE, client credentials and redirect URIs. This provider
stores what they need and issues a code only after the owner confirmed the request on the host and then approved it
on the passkey page.

The page is genuine whoever started the request, so a passkey alone does not show that the owner did. The page
therefore shows a code that stands for that one signed request, and the owner types it into ownmail mcp approve.

The redirect to a client names this server in iss (RFC 9207), and the client compares it with the server it
meant to use. Without it, a malicious server in the same client could send the owner here and receive the code.
The SDK does not announce iss, and it redirects errors to addresses that anyone can register, so routes()
replaces its metadata and authorization routes. It also replaces the registration route, to limit the rate.

A store call can wait for another process's write lock, so it runs on a worker thread. The event loop then keeps
answering other requests.
"""

import secrets
import sqlite3
import time
from urllib.parse import parse_qs, urlsplit

from mcp.server.auth.handlers.authorize import AuthorizationHandler
from mcp.server.auth.handlers.metadata import MetadataHandler
from mcp.server.auth.handlers.register import RegistrationHandler
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.routes import (
    AUTHORIZATION_PATH,
    REGISTRATION_PATH,
    REVOCATION_PATH,
    TOKEN_PATH,
    build_metadata,
    cors_middleware,
)
from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import RequestBodyLimitMiddleware
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import BaseRoute, Route, request_response

from ownmail.mcp_passkeys import (
    PasskeyStore,
    Refused,
    StoreUnavailable,
    Unconfirmed,
    has_confirmations,
    log,
    token_digest,
)
from ownmail.mcp_state import SignedState
from ownmail.terminal import printable
from ownmail.web_hosts import LOOPBACK_HOSTS, normalize_host

APPROVAL_LIFETIME = 600
CODE_LIFETIME = 60
ACCESS_LIFETIME = 3600
REFRESH_LIFETIME = 30 * 24 * 3600
# The list of clients shows the last use. Recording it at most this often spares a write for most tool calls.
USE_INTERVAL = 300
# Anyone can register a client. These bounds cap the store at tens of megabytes. New clients push out the oldest
# that the owner never approved. If that client was waiting for approval and has no secret, approve() restores it.
MAX_UNUSED_CLIENTS = 10000
MAX_CLIENT_INFO = 4096
# At this rate strangers need over 30 minutes to push out a client, and an approval lasts 10. The limit is global,
# because behind a proxy or tunnel every request can come from the same address. Only registration is limited, so
# clients that are already registered keep working during a flood.
REGISTRATIONS_PER_SECOND = 5
REGISTRATION_BURST = 20
# Twice the metadata that is kept, for whitespace and fields that are not.
MAX_REGISTRATION_BODY = 8192
# The other OAuth requests carry a few short fields and a state that the client chooses.
MAX_OAUTH_BODY = 65536


def _issue(db: sqlite3.Connection, grant_id: int, kind: str, lifetime: int) -> str:
    token = secrets.token_urlsafe(32)
    db.execute(
        "INSERT INTO tokens (digest, grant_id, kind, expires) VALUES (?, ?, ?, ?)",
        (token_digest(token), grant_id, kind, int(time.time()) + lifetime),
    )
    return token


class RegistrationLimit:
    """Allow a burst of registrations, then a steady rate. Only the event loop may call take()."""

    def __init__(self):
        self.available = REGISTRATION_BURST
        self.updated = time.monotonic()

    def take(self) -> bool:
        now = time.monotonic()
        refill = (now - self.updated) * REGISTRATIONS_PER_SECOND
        self.available = min(REGISTRATION_BURST, self.available + refill)
        self.updated = now
        if self.available < 1:
            return False
        self.available -= 1
        return True


class ApprovalRedirectHandler(AuthorizationHandler):
    """Redirect only to the approval page, and show errors here.

    The SDK sends an error to the client's redirect URI. Anyone can register one, so a link to this server could
    open any site (RFC 9700 section 4.11.2).
    """

    async def handle(self, request: Request) -> Response:
        response = await super().handle(request)
        location = response.headers.get("location")
        if location is None or location.startswith(self.provider.approval_url):
            return response
        # The SDK adds its error last. Its description can quote the request, so show only the code.
        error = parse_qs(urlsplit(location).query)["error"][-1]
        message = f"ownmail did not accept this authorization request: {error}."
        return PlainTextResponse(message, status_code=400, headers={"Cache-Control": "no-store"})


class OAuthProvider(OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]):
    def __init__(self, store: PasskeyStore, host: str, redirect_hosts: frozenset[str] | None = None):
        self.store = store
        self.host = host
        self.redirect_hosts = redirect_hosts
        self.issuer = f"https://{host}"
        self.resource = f"{self.issuer}/mcp"
        self.approval_url = f"{self.issuer}/passkey/approve?request="
        self.state = SignedState()
        self.registrations = RegistrationLimit()

    def routes(self, settings: AuthSettings, sdk_routes: list[BaseRoute]) -> list[BaseRoute]:
        """Return the app's routes with ownmail's own in place of the SDK's for the same paths."""
        metadata = build_metadata(
            settings.issuer_url,
            settings.service_documentation_url,
            settings.client_registration_options,
            settings.revocation_options,
        )
        metadata.authorization_response_iss_parameter_supported = True
        authorize = request_response(ApprovalRedirectHandler(self).handle)
        registration = RegistrationHandler(self, options=settings.client_registration_options)
        register = RequestBodyLimitMiddleware(request_response(registration.handle), MAX_REGISTRATION_BODY)

        async def limited_register(_request: Request):
            if self.registrations.take():
                return register  # Starlette calls the result as an ASGI app, as it does a response.
            return JSONResponse(
                {"error": "too_many_requests", "error_description": "Too many registrations. Try again later."},
                status_code=429,
                headers={"Cache-Control": "no-store", "Retry-After": "1"},
            )

        own = [
            Route(
                "/.well-known/oauth-authorization-server",
                cors_middleware(MetadataHandler(metadata).handle, ["GET", "OPTIONS"]),
                methods=["GET", "OPTIONS"],
            ),
            Route(
                AUTHORIZATION_PATH,
                RequestBodyLimitMiddleware(authorize, MAX_OAUTH_BODY),
                methods=["GET", "POST"],
            ),
            Route(
                REGISTRATION_PATH,
                cors_middleware(limited_register, ["POST", "OPTIONS"]),
                methods=["POST", "OPTIONS"],
            ),
        ]
        for route in sdk_routes:
            if isinstance(route, Route) and route.path in (TOKEN_PATH, REVOCATION_PATH):
                route.app = RequestBodyLimitMiddleware(route.app, MAX_OAUTH_BODY)
        # A leftover SDK route would answer any method that a later SDK adds to it, without ownmail's checks.
        replaced = {route.path for route in own}
        return own + [route for route in sdk_routes if not (isinstance(route, Route) and route.path in replaced)]

    def _redirect_allowed(self, uri: str) -> bool:
        """Whether the owner's list, if there is one, has the host of this redirect URI."""
        if self.redirect_hosts is None:
            return True
        parts = urlsplit(uri)
        host = normalize_host(parts.netloc) or ""
        name = host.removesuffix(f":{parts.port}")
        if name in LOOPBACK_HOSTS:
            # A native client listens on whatever port is free, so an entry without a port covers every port.
            port = parts.port or (443 if parts.scheme == "https" else 80)
            return name in self.redirect_hosts or f"{name}:{port}" in self.redirect_hosts
        return host in self.redirect_hosts

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return await run_in_threadpool(self._client, client_id)

    def _client(self, client_id: str) -> OAuthClientInformationFull | None:
        with self.store.connect() as db:
            row = db.execute("SELECT info FROM clients WHERE id = ?", (client_id,)).fetchone()
        return OAuthClientInformationFull.model_validate_json(row["info"]) if row else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if not client_info.redirect_uris:
            raise RegistrationError("invalid_redirect_uri", "Name at least one redirect address")
        for uri in client_info.redirect_uris:
            # MCP allows only these. The approval page navigates to the URI, so a javascript: URI must not pass.
            allowed = uri.scheme == "https" or (
                uri.scheme == "http" and uri.host in ("localhost", "127.0.0.1", "[::1]")
            )
            # The redirect keeps the URI's query, so an iss there would reach the client ahead of the real one.
            has_issuer = "iss" in parse_qs(uri.query or "", keep_blank_values=True)
            if not allowed or not uri.host or uri.username or uri.password or uri.fragment is not None or has_issuer:
                raise RegistrationError(
                    "invalid_redirect_uri",
                    "Use https, or http on a loopback host, without credentials, a fragment or an iss parameter",
                )
            if not self._redirect_allowed(str(uri)):
                raise RegistrationError("invalid_redirect_uri", "This server does not accept that redirect host")
        info = client_info.model_dump_json(exclude_none=True)
        if len(info) > MAX_CLIENT_INFO:
            raise RegistrationError("invalid_client_metadata", "Client metadata is too large")
        await run_in_threadpool(self._add_client, client_info.client_id, info)

    def _add_client(self, client_id: str, info: str) -> None:
        with self.store.connect() as db:
            db.execute("INSERT INTO clients (id, info) VALUES (?, ?)", (client_id, info))
            db.execute(
                """DELETE FROM clients WHERE rowid IN (
                       SELECT rowid FROM clients WHERE id NOT IN (SELECT client_id FROM grants)
                       ORDER BY rowid DESC LIMIT -1 OFFSET ?)""",
                (MAX_UNUSED_CLIENTS,),
            )

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        # Another MCP server can send its clients here to get a token, and they would then hand that token to it.
        # Accept only a client that names this server as the token's destination.
        if (params.resource or "").removesuffix("/") != self.resource:
            raise AuthorizeError("invalid_target")
        # The client can be registered since before the owner set the list.
        if not self._redirect_allowed(str(params.redirect_uri)):
            raise AuthorizeError("unauthorized_client")
        request = self.state.issue(
            "approval",
            APPROVAL_LIFETIME,
            {
                "client_id": client.client_id,
                # A client secret must not appear in a URL.
                "client_info": None if client.client_secret else client.model_dump_json(exclude_none=True),
                "state": params.state,
                "scope": " ".join(params.scopes or []),
                "code_challenge": params.code_challenge,
                "redirect_uri": str(params.redirect_uri),
                "redirect_uri_explicit": params.redirect_uri_provided_explicitly,
            },
        )
        return self.approval_url + request

    def pending(self, request) -> dict:
        """Return the authorization request that authorize() signed, if its redirect host is still allowed."""
        approval = self.state.read("approval", request)
        if not approval or not self._redirect_allowed(approval["redirect_uri"]):
            raise Refused
        return approval

    def describe(self, request) -> dict:
        """Say where the browser sends the authorization code and what to confirm on the host, for the approval page.

        The client's name is left out. The client chooses it, so it could mislead the owner.
        """
        approval = self.pending(request)
        code = self.state.code(request)
        return {
            "request": request,
            "destination": urlsplit(approval["redirect_uri"]).netloc,
            "code": "-".join(code[start : start + 4] for start in range(0, len(code), 4)),
        }

    def require_confirmation(self, request) -> None:
        self.pending(request)
        if not self.store.confirmed(self.state.code(request)):
            raise Unconfirmed

    def approve(self, request) -> str:
        """Use up the owner's confirmation and return the client's redirect with a single-use code.

        The caller has verified the passkey, in a ceremony that started after require_confirmation().
        """
        approval = self.pending(request)
        with self.store.connect(grant_times=True) as db:
            if not has_confirmations(db):
                raise Unconfirmed
            confirmed = db.execute(
                "DELETE FROM confirmations WHERE code = ? AND expires > ?", (self.state.code(request), int(time.time()))
            )
            if not confirmed.rowcount:
                raise Unconfirmed
            if approval["client_info"]:
                # Clients are pushed out only while the table is full. A revoke empties it, which ends this request
                # unless strangers fill the table again before the owner approves.
                db.execute(
                    "INSERT OR IGNORE INTO clients (id, info) SELECT ?, ? WHERE (SELECT count(*) FROM clients) >= ?",
                    (approval["client_id"], approval["client_info"], MAX_UNUSED_CLIENTS),
                )
            try:
                grant_id = db.execute(
                    """INSERT INTO grants (client_id, resource, scope, code_challenge, redirect_uri, redirect_uri_explicit,
                                           approved)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        approval["client_id"],
                        self.resource,
                        approval["scope"],
                        approval["code_challenge"],
                        approval["redirect_uri"],
                        approval["redirect_uri_explicit"],
                        int(time.time()),
                    ),
                ).lastrowid
            except sqlite3.IntegrityError as error:
                # The owner revoked the client after it asked.
                raise Refused from error
            code = _issue(db, grant_id, "code", CODE_LIFETIME)
        host = printable(urlsplit(approval["redirect_uri"]).netloc)
        log(f"Approved an MCP client for {host}. To end its access: ownmail mcp revoke {grant_id}")
        return construct_redirect_uri(approval["redirect_uri"], code=code, state=approval["state"], iss=self.issuer)

    def _load(self, kind: str, token: str, client_id: str | None = None) -> dict | None:
        try:
            digest = token_digest(token)
        except Refused:
            return None
        now = int(time.time())
        with self.store.connect() as db:
            row = db.execute(
                """SELECT grants.*, tokens.expires, tokens.used FROM tokens JOIN grants ON grants.id = tokens.grant_id
                   WHERE digest = ? AND kind = ? AND expires > ? AND client_id = coalesce(?, client_id)""",
                (digest, kind, now, client_id),
            ).fetchone()
            if row and row["used"] is not None:
                # Two holders have this code or refresh token and one may be a thief, so end the access of both.
                db.execute("DELETE FROM tokens WHERE grant_id = ?", (row["id"],))
                return None
        if not row:
            return None
        if kind == "access":
            self._record_use(row, now)
        return {
            "client_id": row["client_id"],
            "scopes": row["scope"].split(),
            "expires_at": row["expires"],
            "resource": row["resource"],
            "code_challenge": row["code_challenge"],
            "redirect_uri": row["redirect_uri"],
            "redirect_uri_provided_explicitly": bool(row["redirect_uri_explicit"]),
        }

    def _record_use(self, grant: sqlite3.Row, now: int) -> None:
        # A grant from an earlier release lacks the column until something adds it.
        if "last_used" in grant.keys() and now - (grant["last_used"] or 0) < USE_INTERVAL:
            return
        try:
            with self.store.connect(grant_times=True) as db:
                db.execute("UPDATE grants SET last_used = ? WHERE id = ?", (now, grant["id"]))
        except StoreUnavailable:
            pass  # The store is busy. Answer the request, and let a later one record the use.

    def _exchange(self, token: str) -> OAuthToken:
        """Use up a code or refresh token and issue the next pair."""
        digest = token_digest(token)
        now = int(time.time())
        with self.store.connect(grant_times=True) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT grant_id, scope FROM tokens JOIN grants ON grants.id = tokens.grant_id
                   WHERE digest = ? AND used IS NULL""",
                (digest,),
            ).fetchone()
            if row:
                # Keep the used token past its own expiry. If anyone presents it again, _load() ends the grant.
                db.execute(
                    "UPDATE tokens SET used = ?, expires = ? WHERE digest = ?", (now, now + REFRESH_LIFETIME, digest)
                )
                # Earlier access tokens keep their hour. Ending them now would fail the client's requests in flight.
                access = _issue(db, row["grant_id"], "access", ACCESS_LIFETIME)
                refresh = _issue(db, row["grant_id"], "refresh", REFRESH_LIFETIME)
                db.execute("UPDATE grants SET last_used = ? WHERE id = ?", (now, row["grant_id"]))
                db.execute("DELETE FROM tokens WHERE expires <= ?", (now,))
        if not row:
            # TokenError is frozen, so raising it through the connect() context manager would fail.
            raise TokenError("invalid_grant", "The grant was revoked")
        return OAuthToken(
            access_token=access, expires_in=ACCESS_LIFETIME, refresh_token=refresh, scope=row["scope"] or None
        )

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        fields = await run_in_threadpool(self._load, "code", authorization_code, client.client_id)
        return AuthorizationCode(code=authorization_code, **fields) if fields else None

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        return await run_in_threadpool(self._exchange, authorization_code.code)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        fields = await run_in_threadpool(self._load, "refresh", refresh_token, client.client_id)
        return RefreshToken(token=refresh_token, **fields) if fields else None

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        return await run_in_threadpool(self._exchange, refresh_token.token)

    async def load_access_token(self, token: str) -> AccessToken | None:
        fields = await run_in_threadpool(self._load, "access", token)
        return AccessToken(token=token, **fields) if fields else None

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        await run_in_threadpool(self._end_grant, token.token)

    def _end_grant(self, token: str) -> None:
        with self.store.connect() as db:
            db.execute(
                "DELETE FROM tokens WHERE grant_id = (SELECT grant_id FROM tokens WHERE digest = ?)",
                (token_digest(token),),
            )
