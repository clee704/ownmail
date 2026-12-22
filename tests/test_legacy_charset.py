"""Undeclared legacy text keeps its characters. Every sentence here is invented."""

import itertools

import pytest

from ownmail.legacy_charset import SAMPLE_BYTES, detect_undeclared_legacy
from ownmail.message_content import _decode_html_body, _decode_text_body
from ownmail.parser import EmailParser

RUSSIAN = """
Привет, как дела?
Спасибо!
Спасибо за письмо.
Добрый день! Высылаю счёт за ноябрь.
С уважением, Иван Петров
СРОЧНО! Ответьте до конца дня.
Проверьте, пожалуйста, вложенный файл.
Книга лежит на столе у окна.
Начальник просит прислать отчёт до обеда.
Рейс задержан из-за тумана.
Скидка 20% на всю обувь!
Поезд прибывает на второй путь.
""".strip().splitlines()
CHINESE = """
谢谢你的来信。
会议改到明天下午三点。
请查看附件中的发票。
您的订单已经发货，预计周五送达。
今天天气很好，我们去公园吧。
隔壁新开的面馆排队的人特别多。
由于台风影响，航班全部取消。
对不起，我记错时间了。
电脑坏了，正在修。
请携带身份证办理入住。
""".strip().splitlines()
JAPANESE = """
こんにちは
ありがとうございます。
会議は明日の午後三時に変更になりました。
添付ファイルをご確認ください。
請求書を送付いたします。
カレーを食べたい。
部長に資料を渡してください。
駅前に新しいパン屋ができた。
ログインできません。
見積もりを確認しました。
""".strip().splitlines()
LEGACY_TEXTS = [
    *(pytest.param(RUSSIAN, encoding, id=encoding) for encoding in ("cp1251", "koi8-r")),
    pytest.param(CHINESE, "gb2312", id="gb2312"),
    pytest.param(JAPANESE, "shift_jis", id="shift_jis"),
]

KOREAN_WORDS = """
네 예 응 아니요 감사합니다 안녕 지하 주하 주소 회의 확인 내일 전화 문자 메일 영수증 환불 서울 부산 강남역 홍길동 병원 밥 물 술 커피
피자 냉면 짜장면 헐 왜 집 차 돈 눈 꽃 봄 좋아 싫어 그래 이따 완료 긴급 굿 끝 넵
ㅋㅋㅋ ㅎㅎ ㅠㅠ ㅇㅋ ㅋㅋㅋㅋㅋㅋㅋㅋ
""".split()
KOREAN_SENTENCES = """
안녕하세요 반갑습니다
넵 ㅎㅎ
네 확인했습니다 ㅋㅋ
앗 죄송해요ㅠㅠ 날짜를 착각했네요
회의 시간이 내일 오후 세 시로 바뀌었습니다.
첨부 파일을 확인하시고 의견 부탁드립니다.
저녁 먹었어? 나 지금 퇴근해.
비밀번호를 변경하시려면 아래 링크를 눌러 주세요.
“내일 뵙겠습니다.” 라고 하셨어요…
★특가★ 겨울 외투 최대 70% 할인!
■ 신청 기간: 3월 1일 ~ 3월 31일
㈜한빛상사 귀중 ― 납품 일정 안내
온도는 영하 5℃, 습도는 40%입니다. → 난방을 켜세요.
예식장 뷔페가 꽤 훌륭했다던데
흙먼지가 뿌옇게 일었다
홍길동(洪吉童) 드림
金대리님 확인 부탁드립니다.
李 부장 前 상무
韓·美 정상회담이 내일 열린다.
大韓民國은 民主共和國이다.
大韓民國 憲法 第一條
甲과 乙은 다음과 같이 계약한다.
謹賀新年
祝 結婚
賻儀
感謝
漢字
金永三 大統領
敎育 課程 改編案 年末 精算 案內
會議 資料 添附합니다
""".strip().splitlines()
CP949_ONLY = ["똠방각하의 메시지를 확인하세요", "펲시콜라 한 캔이랑 햄버거 주세요", "뷁", "아햏햏"]
# As GBK, these rare syllables read as common Chinese characters.
RARE_HANGUL = ["콱봤돨콱봤돨콱봤돨", "콱봤돨콱봤돨콱봤돨뷁"]


def assert_kept(text, encoding):
    payload = text.encode(encoding)
    html = f"<html><body><p>{text}</p></body></html>"
    assert _decode_text_body(payload, None) == text
    assert _decode_html_body(html.encode(encoding), None) == html
    assert EmailParser.parse_file(content=b"Content-Type: text/plain\r\n\r\n" + payload)["body"] == text


@pytest.mark.parametrize(
    "text, encoding", [(text, param.values[1]) for param in LEGACY_TEXTS for text in param.values[0]]
)
def test_undeclared_sentences_keep_their_text(text, encoding):
    assert_kept(text, encoding)


@pytest.mark.parametrize(
    "text, encoding",
    [
        *itertools.product(KOREAN_WORDS + KOREAN_SENTENCES, ["euc-kr", "cp949"]),
        *((text, "cp949") for text in CP949_ONLY[:2]),
    ],
)
def test_undeclared_korean_stays_korean(text, encoding):
    assert_kept(text, encoding)


def test_korean_is_never_named_as_another_charset():
    subjects = ["저는", "우리 팀은", "김 과장님이", "어머니께서", "모두", "李 대리가", "株式會社 한빛이"]
    objects = ["보고서를", "새 주소를", "점심을", "표를", "열쇠를", "契約書를", "資料를"]
    verbs = ["보냈습니다.", "확인했어요", "잃어버렸다", "찾고 있어요.", "바꿨대.", "檢討 중"]
    sentences = [" ".join(words) for words in itertools.product(subjects, objects, verbs)]
    pairs = [
        "".join(pair) for pair in itertools.product("가나다라마바사아자차카타파하기니리시이지도로보수주", repeat=2)
    ]

    named = {
        text: charset
        for text in KOREAN_WORDS + KOREAN_SENTENCES + CP949_ONLY + RARE_HANGUL + sentences + pairs
        if (charset := detect_undeclared_legacy(text.encode("cp949"))) not in (None, "euc-kr")
    }
    assert named == {}


@pytest.mark.parametrize(
    "text, encoding",
    [("Привет", "cp1251"), ("你好", "gb2312"), ("請求書", "shift_jis"), ("ÄÖÜ äöü", "iso-8859-1")],
)
def test_too_little_evidence_names_no_charset(text, encoding):
    assert detect_undeclared_legacy(text.encode(encoding)) is None


@pytest.mark.parametrize("texts, encoding", LEGACY_TEXTS)
@pytest.mark.parametrize("shift", [0, 1])
def test_long_bodies_are_judged_from_their_first_legacy_character(texts, encoding, shift):
    # Each shift puts the end of the sample at a different byte of a character.
    text = "a" * SAMPLE_BYTES + "\n" + "-" * shift + "\n".join(texts) * 60
    assert len(text.encode(encoding)) > 2 * SAMPLE_BYTES

    assert _decode_text_body(text.encode(encoding), None) == text


def test_damage_after_the_sample_does_not_stop_decoding():
    payload = "\n".join(CHINESE * 60).encode("gb2312") + b"\xff"

    assert detect_undeclared_legacy(payload) == "gbk"
    assert len(_decode_text_body(payload, None)) > 0


def test_control_garbage_names_no_charset():
    assert detect_undeclared_legacy("Спасибо за письмо.".encode("cp1251") + b"\x01" * 20) is None
    assert detect_undeclared_legacy(b"plain" + b"\x01") is None
