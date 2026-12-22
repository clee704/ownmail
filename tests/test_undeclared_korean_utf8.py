"""Undeclared Korean words whose EUC-KR bytes are also valid UTF-8."""

import pytest

from ownmail.message_content import _decode_text_body
from tests.test_legacy_charset import assert_kept


@pytest.mark.parametrize("text", ["치킨", "키", "커튼, 치킨!", "치킨 2 + 1", "책 치킨", "치킨 good", "환호"])
def test_undeclared_korean_words_stay_korean(text):
    text.encode("euc-kr").decode("utf-8")  # The bytes are ambiguous.
    assert_kept(text, "euc-kr")


@pytest.mark.parametrize(
    "text",
    [
        "å",
        "Ele é meu irmão",
        "Där är en å på en ö",
        "Está aquí o allí",
        "« Où ça ? »",
        "L'HAŸ-LES-ROSES",
        "Kde je ten nůž?",
        "Jis eina į namus",
        "Atidaryk šį langą",
        "Sistēmas kļūda",
    ],
)
def test_undeclared_utf8_words_are_not_read_as_korean(text):
    assert_kept(text, "utf-8")


def test_latin1_declaration_is_not_overridden_by_korean():
    assert _decode_text_body("치킨 good".encode("euc-kr"), "iso-8859-1") == "ġŲ good"
