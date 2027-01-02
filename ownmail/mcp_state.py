"""Signed state that the browser holds between MCP authorization steps."""

import hmac
import json
import secrets
import time
from base64 import b32encode

from webauthn import base64url_to_bytes
from webauthn.helpers import bytes_to_base64url

# A lifetime must include the time that the host sleeps, which time.monotonic() leaves out on macOS and Linux, and
# must not grow when someone sets the clock back, as with time.time(). Linux calls such a clock CLOCK_BOOTTIME.
# macOS has no clock of that name, and there CLOCK_MONOTONIC_RAW keeps counting during sleep. On Linux it does not.
# Windows has neither.
_CLOCK = getattr(time, "CLOCK_BOOTTIME", None) or getattr(time, "CLOCK_MONOTONIC_RAW", None)


CODE_LENGTH = 12


def _now() -> float:
    return time.monotonic() if _CLOCK is None else time.clock_gettime(_CLOCK)


class SignedState:
    """Keep pending steps out of server memory, where strangers' requests could displace the owner's.

    The holder can read a value but not change it. Values end with their lifetime or the process.
    """

    def __init__(self):
        self.key = secrets.token_bytes(32)

    def _signature(self, purpose: str, payload: str) -> str:
        return bytes_to_base64url(hmac.digest(self.key, f"{purpose}.{payload}".encode("ascii"), "sha256"))

    def issue(self, purpose: str, lifetime: int, data: dict) -> str:
        document = json.dumps({"data": data, "expires": _now() + lifetime})
        payload = bytes_to_base64url(document.encode("ascii"))
        return f"{payload}.{self._signature(purpose, payload)}"

    def code(self, value: str) -> str:
        """Return 60 bits that stand for a value from issue(), for a person to type.

        Only this process can compute them, so a stranger must ask it about each value to find two that share a code.
        """
        digest = hmac.digest(self.key, f"code.{value}".encode("ascii"), "sha256")
        return b32encode(digest)[:CODE_LENGTH].decode("ascii")

    def read(self, purpose: str, value) -> dict | None:
        """Return the data issued for this purpose, or None if it was altered or has expired."""
        if not isinstance(value, str) or not value.isascii():
            return None
        payload, _, signature = value.partition(".")
        if not hmac.compare_digest(signature, self._signature(purpose, payload)):
            return None
        document = json.loads(base64url_to_bytes(payload))
        return document["data"] if document["expires"] > _now() else None
