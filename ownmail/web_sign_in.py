"""Optional passkey sign-in for the web interface.

While it is on, every request needs a session apart from the sign-in page and
the files that hold no mail. The session token is a random value in a host-only,
HttpOnly, SameSite=Strict cookie, and the store keeps only its digest. The
server listens on this computer alone, behind a proxy that provides HTTPS.
"""

from urllib.parse import quote, urlencode

import waitress
from flask import Response, abort, jsonify, redirect, request

from ownmail.mcp_passkeys import SESSION_LIFETIME, PasskeyStore, Refused, StoreUnavailable, passkey_host, token_digest
from ownmail.passkey_ceremony import (
    COOKIE,
    LIFETIME,
    MAX_BODY,
    CeremonyFailed,
    PasskeyCeremony,
    json_object,
    passkey_page,
)
from ownmail.web_hosts import is_local_path

SESSION_COOKIE = "__Host-ownmail_session"
# Far above any form the reader sends. Waitress would accept a gigabyte.
MAX_REQUEST = 1024 * 1024
# The program's own files, which are the same in every installation, and the app's name.
ASSETS = frozenset({"static", "favicon", "web_manifest"})
PUBLIC_ENDPOINTS = ASSETS | {"passkey_page", "passkey_options", "passkey_answer"}


def _set_cookie(response, name, value, lifetime):
    response.set_cookie(name, value, max_age=lifetime, secure=True, httponly=True, samesite="Strict")


def _is_navigation():
    """Whether the browser would show the response as a page."""
    if "Sec-Fetch-Mode" in request.headers:
        return request.headers["Sec-Fetch-Mode"] == "navigate" and request.headers.get("Sec-Fetch-Dest") == "document"
    return "text/html" in request.headers.get("Accept", "")


def _refuse(status, message):
    if _is_navigation():
        return Response(message + "\n", status=status, mimetype="text/plain")
    response = jsonify(error=message)
    response.status_code = status
    return response


def _json_body():
    """Return the request's JSON object, reading no more than MAX_BODY."""
    if request.mimetype != "application/json":
        abort(415)
    if (request.content_length or 0) > MAX_BODY:
        abort(413)
    data = json_object(request.get_data())
    if data is None:
        abort(400)
    return data


class SignIn:
    """Sign-in at one HTTPS address, with the passkeys enrolled for it on this computer."""

    def __init__(self, host: str, store: PasskeyStore):
        self.host = passkey_host(host)
        self.origin = f"https://{self.host}"
        self.store = store
        self.ceremony = PasskeyCeremony(store)

    def register_gate(self, app):
        """Refuse every request without a session, whatever route it names.

        Register this right after the Host check, so nothing reads a stranger's
        request further.
        """

        @app.before_request
        def require_session():
            if request.endpoint in PUBLIC_ENDPOINTS:
                return None
            if self.store.use_session(self.host, request.cookies.get(SESSION_COOKIE)):
                return None
            if not _is_navigation():
                return _refuse(401, "You are signed out. Reload the page to sign in.")
            # request.url holds decoded characters that is_local_path would refuse, such as a backslash.
            query = request.query_string.decode("latin-1")
            target = quote(request.path) + (f"?{query}" if query else "")
            # A page that was not opened with GET cannot be opened again after sign-in.
            return redirect("/passkey" + ("?" + urlencode({"next": target}) if request.method == "GET" else ""), 303)

        @app.after_request
        def keep_out_of_caches(response):
            if request.endpoint not in ASSETS:
                response.headers["Cache-Control"] = "no-store"
            return response

        enroll = (
            "run this on the server, with the --config and --archive-root options that ownmail serve uses: "
            f"ownmail passkey enroll --host {self.host} --label NAME"
        )

        @app.errorhandler(StoreUnavailable)
        def store_unavailable(error):
            return _refuse(503, f"Cannot open the passkey store. If it is missing, {enroll}")

        @app.errorhandler(Refused)
        def refused(error):
            return _refuse(403, f"No valid passkey or link. To add a passkey, {enroll}")

        @app.errorhandler(CeremonyFailed)
        def ceremony_failed(error):
            return _refuse(401, "The passkey could not be verified.")

    def register_pages(self, app, csrf_token):
        """Add the sign-in page and its requests, which pass the same CSRF checks as any other."""

        def subject(action, data):
            return token_digest(data.get("token")).hex() if action == "enroll" else None

        @app.get("/passkey", endpoint="passkey_page")
        def show_page():
            if not self.store.known_host(self.host):
                raise Refused
            target = request.args.get("next", "")
            return passkey_page(reader={"csrf": csrf_token(), "next": target if is_local_path(target) else "/"})

        @app.post("/passkey/<any('enroll', 'sign-in'):action>/options")
        def passkey_options(action):
            options, cookie = self.ceremony.begin(self.host, action, subject(action, _json_body()))
            response = jsonify(options)
            _set_cookie(response, COOKIE, cookie, LIFETIME)
            return response

        @app.post("/passkey/<any('enroll', 'sign-in'):action>")
        def passkey_answer(action):
            data = _json_body()
            answer = (subject(action, data), data.get("credential"), request.cookies.get(COOKIE))
            response = jsonify(ok=True)
            if action == "enroll":
                self.ceremony.enroll(self.host, *answer)
            else:
                key_id = self.ceremony.verify(self.host, action, *answer)
                token = self.store.start_session(key_id, request.cookies.get(SESSION_COOKIE))
                _set_cookie(response, SESSION_COOKIE, token, SESSION_LIFETIME)
            return response

        @app.post("/passkey/sign-out")
        def sign_out():
            self.store.end_session(request.cookies.get(SESSION_COOKIE))
            response = redirect("/passkey", 303)
            response.delete_cookie(SESSION_COOKIE, secure=True, httponly=True, samesite="Strict")
            return response

    def serve(self, app, host, port):
        """Serve the app until the process is told to stop.

        The proxy ends HTTPS, so every request gets the scheme that the browser
        used. Nothing reads forwarding headers.
        """
        waitress.serve(
            app, host=host, port=port, threads=8, url_scheme="https", ident=None, max_request_body_size=MAX_REQUEST
        )
