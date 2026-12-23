"""Tell copies of one message from different messages that reuse its Message-ID.

Servers and export tools add headers such as Received or X-Gmail-Labels to a
copy, so only what the sender wrote is compared.
"""

import hashlib
from email.message import Message
from email.parser import BytesHeaderParser

SENDER_HEADERS = ("from", "to", "cc", "date", "subject", "content-type", "content-transfer-encoding")


def sender_headers(message: Message) -> tuple[tuple[str, str], ...]:
    """Return the headers that every copy of a message shares, however folded."""
    # raw_items keeps raw 8-bit bytes, which the usual access shows as U+FFFD
    fields = [(name.lower(), " ".join(str(value).split())) for name, value in message.raw_items()]
    return tuple(sorted((name, value) for name, value in fields if name in SENDER_HEADERS))


def fingerprint(raw_data: bytes) -> str:
    """Hash the shared headers and the body, whatever the line endings."""
    message = BytesHeaderParser().parsebytes(raw_data)
    headers = repr(sender_headers(message)).encode("utf-8", "surrogateescape")
    # Without the encoding header, get_payload returns the body bytes as they are
    del message["Content-Transfer-Encoding"]
    body = message.get_payload(decode=True).replace(b"\r\n", b"\n").rstrip(b"\n")
    return hashlib.sha256(headers + b"\n" + body).hexdigest()
