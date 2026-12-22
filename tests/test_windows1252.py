"""Windows-1252 punctuation in bodies read as Latin-1. Every sentence here is invented."""

import email
from email.policy import default

import pytest

from ownmail.message_content import _decode_html_body, _decode_text_body
from ownmail.parser import EmailParser
from tests.test_body_charset import body_message

TEXTS = [
    "“Don’t wait” – it costs €5…",
    "’",
    "„Größe“ und ‚Maß‘",
    "“Été” et l’œuvre",
    # More than ten such bytes, which Chinese and Japanese charsets also accept.
    "Aujourd’hui l’équipe n’est pas prête. J’espère qu’elle arrivera d’ici jeudi, qu’il n’y ait rien d’autre.",
    "J’ai vu l’œuvre qu’elle n’aime pas. C’est l’heure, s’il n’est pas malade, d’aller car l’on m’attend.",
    "L’employé… n’a rien dit, l’invité—lui—n’est pas venu, et j’ignore s’il m’écoute ou qu’il n’entend rien.",
]


@pytest.mark.parametrize("text", TEXTS)
@pytest.mark.parametrize("declared", [None, "us-ascii", "utf-8", "iso-8859-1", "latin1"])
@pytest.mark.parametrize("content_type", ["text/plain", "text/html"])
def test_punctuation_is_kept_in_display_and_indexing(text, declared, content_type):
    raw, body = body_message(text, "cp1252", declared, content_type)
    payload = email.message_from_bytes(raw, policy=default).get_payload(decode=True)
    decoder = _decode_html_body if content_type == "text/html" else _decode_text_body

    assert decoder(payload, declared) == body
    assert EmailParser.parse_file(content=raw)["body"] == text
    assert EmailParser.parse_file(content=raw, for_reading=True)["body"] == text


def test_latin1_html_meta_keeps_punctuation():
    body = '<meta charset="iso-8859-1"><p>It’s ready</p>'

    assert _decode_html_body(body.encode("cp1252"), None) == body


@pytest.mark.parametrize("declared", [None, "iso-8859-1"])
@pytest.mark.parametrize("byte", [0x81, 0x8D, 0x8F, 0x90, 0x9D])
def test_an_unassigned_windows1252_byte_keeps_latin1(declared, byte):
    payload = b"It\x92s caf\xe9 " + bytes([byte])

    assert _decode_text_body(payload, declared) == payload.decode("iso-8859-1")
