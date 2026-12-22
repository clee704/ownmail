"""Undeclared Latin-1 text keeps its accents. Every sentence here is invented."""

import pytest

from tests.test_legacy_charset import assert_kept

# As EUC-KR, each pair of high bytes here is one Korean or Chinese character.
ADJACENT_ACCENTS = """
A situação mudou ontem.
Informações sobre a entrega
MANUTENÇÃO E INSCRIÇÕES
La lingüística me gusta
LINGÜÍSTICA GENERAL
Averigüé eso
Argüí con el vecino
¿Él viene hoy?
¡Únete al equipo!
Compte créé
Théâtre municipal
Viele Grüße
Gemäß Absprache
Das Brot ist süß
En blåögd katt
MILJÖÅRET
En blåøjet dreng
""".strip().splitlines()
# More than ten accents, where GBK and Shift_JIS were also tried.
LONG_TEXTS = [
    "Die Tür klemmt, fünf Stühle fehlen und zwölf Bücher müssen zurück. Natürlich prüfen wir das regelmäßig.",
    "Das neue «Café» ist geöffnet. Für später: fünf Stühle, zwölf Bücher und Äpfel für die Küche.",
    "Le «\xa0Théâtre\xa0» géant présente des pièces très célèbres, même en février.",
    "As inscrições e doações começam às nove. As opções de manutenção têm preços diferentes.",
]
# Korean bodies whose bytes come close to the accents above.
KOREAN_LOOKALIKES = [
    "왜",
    "옷",
    "왜 안 돼",
    "와A",
    "A와B",
    "A이B",
    "A합B",
    "PC방",
    "TV켜",
    "KT社",
    "test中",
    "A플",
    "OK이",
    "春",
]


@pytest.mark.parametrize("text", ADJACENT_ACCENTS + LONG_TEXTS)
def test_undeclared_latin1_keeps_its_accents(text):
    assert_kept(text, "iso-8859-1")


@pytest.mark.parametrize("text", KOREAN_LOOKALIKES)
def test_korean_that_resembles_accents_stays_korean(text):
    assert_kept(text, "euc-kr")
