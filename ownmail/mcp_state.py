"""Signed state that the browser holds between MCP authorization steps."""

import hmac
import json
import secrets
import time

from webauthn import base64url_to_bytes
from webauthn.helpers import bytes_to_base64url


class SignedState:
    """Keep pending steps out of server memory, where strangers' requests could displace the owner's.

    The holder can read a value but not change it. Values end with their lifetime or the process.
    """

    def __init__(self):
        self.key = secrets.token_bytes(32)

    def _signature(self, purpose: str, payload: str) -> str:
        return bytes_to_base64url(hmac.digest(self.key, f"{purpose}.{payload}".encode("ascii"), "sha256"))

    def issue(self, purpose: str, lifetime: int, data: dict) -> str:
        document = json.dumps({"data": data, "expires": time.monotonic() + lifetime})
        payload = bytes_to_base64url(document.encode("ascii"))
        return f"{payload}.{self._signature(purpose, payload)}"

    def read(self, purpose: str, value) -> dict | None:
        """Return the data issued for this purpose, or None if it was altered or has expired."""
        if not isinstance(value, str) or not value.isascii():
            return None
        payload, _, signature = value.partition(".")
        if not hmac.compare_digest(signature, self._signature(purpose, payload)):
            return None
        document = json.loads(base64url_to_bytes(payload))
        return document["data"] if document["expires"] > time.monotonic() else None
