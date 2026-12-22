"""Decode bytes with a charset name that a message supplies.

The sender controls the name, and Python rejects names in several ways: a
LookupError for an unknown name or a codec that is not a text encoding, a
ValueError for a null character, and a plain UnicodeError from codecs such as
idna and undefined. Every such name counts as unknown here, so a decoder can
try its next charset.
"""

import codecs


def decode_bytes(data: bytes, charset: str, errors: str = "strict") -> str | None:
    """Decode data, or return None when the charset is unknown or does not fit."""
    try:
        return data.decode(charset, errors)
    except (LookupError, ValueError):  # ValueError includes every UnicodeError
        return None


def codec_name(charset: str) -> str | None:
    """Return Python's name for a text encoding, or None when it is unknown."""
    try:
        "".encode(charset)  # codecs.lookup also accepts codecs such as base64
        return codecs.lookup(charset).name
    except (LookupError, ValueError):
        return None
