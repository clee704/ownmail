"""Messages whose charset decodes to unpaired surrogates, which UTF-8 cannot carry."""

import json

import pytest

from ownmail.archive import EmailArchive
from ownmail.message_content import _decode_text_body, decode_header
from ownmail.read_json import read_message_json
from tests.conftest import create_test_app

# UTF-7 for U+DC80, which Python also uses for a raw header byte, and for U+D800.
LOW, HIGH = "+3IA-", "+2AA-"

MESSAGE = """\
From: =?utf-7?Q?Al{0}ice?= <alice@example.com>
To: =?utf-7?Q?Bo{0}b?= <bob@example.com>
Subject: =?utf-7?Q?Hello{0}_world?=
Date: Mon, 1 Jan 2024 00:00:00 +0000
Message-ID: <synthetic@example.com>
MIME-Version: 1.0
Content-Type: multipart/mixed; boundary=B

--B
Content-Type: {1}; charset=utf-7

before {0} after
--B
Content-Type: application/octet-stream
Content-Disposition: attachment; filename="=?utf-7?Q?note+3IA-.txt?="

x
--B
Content-Type: message/rfc822

From: carol@example.com
Subject: =?utf-7?Q?Inner+3IA-_subject?=

inner
--B--
"""


@pytest.mark.parametrize("surrogate", [LOW, HIGH], ids=["low", "high"])
@pytest.mark.parametrize("content_type", ["text/plain", "text/html"])
def test_message_is_displayed_and_indexed_with_its_readable_text(tmp_path, surrogate, content_type):
    source = tmp_path / "source.eml"
    source.write_text(MESSAGE.format(surrogate, content_type))
    archive = EmailArchive(tmp_path / "archive")

    assert archive.import_email(source, account="alice@example.com") == "imported"
    ((email_id, _, subject, sender, *_),) = archive.search("before after hello alice note")
    assert (subject, sender) == ("Hello\ufffd world", "Al\ufffdice <alice@example.com>")

    fields = json.loads(read_message_json(archive, email_id).encode())
    assert fields["body"].strip() == "before \ufffd after"
    assert fields["recipients"] == "Bo\ufffdb <bob@example.com>"
    assert fields["attachment_names"] == ["note\ufffd.txt"]

    with create_test_app(archive).test_client() as client:
        # Printing HTML needs the real sanitizer. PDF export shares the print document.
        for route in ("email", "print") if content_type == "text/plain" else ("email",):
            page = client.get(f"/{route}/{email_id}")
            assert page.status_code == 200
            for text in ("before \ufffd after", "Hello\ufffd world", "Al\ufffdice", "note\ufffd.txt"):
                assert text in page.get_data(as_text=True)
        assert client.get(f"/attachment/{email_id}/0?download").data.strip() == b"x"


def test_display_headers_replace_surrogates():
    assert decode_header("=?utf-7?Q?Hello+3IA-?=") == "Hello\ufffd"
    assert decode_header("=?utf-7?Q?Hello+2AA-?=") == "Hello\ufffd"
    # Base64 cut inside a character takes a separate path.
    assert decode_header("=?utf-7?B?SGVsb?= =?utf-7?B?G8rM0lBLQ?=") == "Hello\ufffd"


def test_surrogate_pairs_become_their_character():
    assert _decode_text_body(rb"party \ud83c\udf89 time", "unicode_escape") == "party 🎉 time"
