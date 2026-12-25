"""WebAuthn steps and the passkey page, shared by the MCP server and the web reader."""

import html
import json
import secrets
import threading
import time
from pathlib import Path

import webauthn
from webauthn.helpers import (
    bytes_to_base64url,
    options_to_json_dict,
    parse_authentication_credential_json,
    parse_client_data_json,
    parse_registration_credential_json,
)
from webauthn.helpers.structs import AuthenticatorSelectionCriteria, ResidentKeyRequirement, UserVerificationRequirement

from ownmail.mcp_passkeys import PasskeyStore, Refused, StoreUnavailable
from ownmail.mcp_state import SignedState

COOKIE = "__Host-ownmail_ceremony"
LIFETIME = 300
MAX_BODY = 65536
REQUIRED = UserVerificationRequirement.REQUIRED
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class CeremonyFailed(Exception):
    """The browser's answer is missing its challenge or does not verify."""


def json_object(body: bytes) -> dict | None:
    """Return the JSON object in a request body, or None for anything else."""
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


class PasskeyCeremony:
    """Create and verify WebAuthn answers.

    The subject names what the owner is confirming, so an answer cannot be used
    for anything else. Each challenge travels in a signed cookie.
    """

    def __init__(self, store: PasskeyStore):
        self.store = store
        self.state = SignedState()
        self.lock = threading.Lock()
        self.used: dict[str, float] = {}

    def begin(self, host: str, action: str, subject: str | None) -> tuple[dict, str]:
        """Return the browser's options and the value of the ceremony cookie."""
        rp_id = host.partition(":")[0]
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
        return options_to_json_dict(options), self.state.issue(action, LIFETIME, ceremony)

    def _open(self, host: str, action: str, subject: str | None, cookie) -> tuple[dict, dict]:
        """Return the pending ceremony and what the verifier must find in the answer."""
        ceremony = self.state.read(action, cookie)
        if not ceremony or ceremony["host"] != host:
            raise CeremonyFailed
        if subject != ceremony["subject"]:
            raise Refused
        return ceremony, {
            "expected_origin": f"https://{host}",
            "expected_rp_id": host.partition(":")[0],
            "expected_challenge": webauthn.base64url_to_bytes(ceremony["challenge"]),
            "require_user_verification": True,
        }

    def _consume(self, challenge: str) -> None:
        """Accept each challenge once.

        Callers must first name an enrolled passkey, so strangers cannot fill this table.
        """
        now = time.monotonic()
        with self.lock:
            self.used = {known: expires for known, expires in self.used.items() if expires > now}
            if challenge in self.used:
                raise Refused
            self.used[challenge] = now + LIFETIME

    def enroll(self, host: str, subject: str, answer, cookie) -> None:
        """Verify a new passkey and store it, which uses up its enrollment link."""
        ceremony, expected = self._open(host, "enroll", subject, cookie)
        try:
            credential = parse_registration_credential_json(answer)
            if parse_client_data_json(credential.response.client_data_json).cross_origin:
                raise CeremonyFailed
            registration = webauthn.verify_registration_response(credential=credential, **expected)
            if registration.credential_id != credential.raw_id:
                raise CeremonyFailed
        except Exception as error:
            # The verifier also raises decoder and cryptography errors on malformed input.
            raise CeremonyFailed from error
        handle = webauthn.base64url_to_bytes(ceremony["handle"])
        self.store.register(host, bytes.fromhex(subject), handle, registration)

    def verify(self, host: str, action: str, subject: str | None, answer, cookie) -> int:
        """Return the ID of the enrolled passkey that signed the answer."""
        ceremony, expected = self._open(host, action, subject, cookie)
        try:
            assertion = parse_authentication_credential_json(answer)
            if parse_client_data_json(assertion.response.client_data_json).cross_origin:
                raise CeremonyFailed
            key = self.store.credential(host, assertion.raw_id, assertion.response.user_handle)
            self._consume(ceremony["challenge"])
            verified = webauthn.verify_authentication_response(
                credential=assertion,
                credential_public_key=key["public_key"],
                credential_current_sign_count=key["sign_count"],
                **expected,
            )
            self.store.record_use(key, verified.new_sign_count)
        except StoreUnavailable:
            raise
        except Exception as error:
            raise CeremonyFailed from error
        return key["id"]


def passkey_page(*, approval: dict | None = None, reader: dict | None = None) -> tuple[str, dict]:
    """Return the passkey page and its headers.

    approval describes the MCP client that asks for access. reader holds the
    web reader's CSRF token and the local URL to open after sign-in.
    """
    nonce = secrets.token_urlsafe(24)
    page = Path(__file__).with_name("templates").joinpath("passkey.html").read_text(encoding="utf-8")
    policy = f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    page = page.replace("{{ nonce }}", nonce)
    for name, value in (("approval", approval), ("reader", reader)):
        page = page.replace(f"{{{{ {name} }}}}", html.escape(json.dumps(value)))
    return page, {**HEADERS, "Content-Security-Policy": policy}
