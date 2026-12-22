"""Recognize undeclared legacy text in Japanese, Russian, Chinese and Western languages.

CP949, the Korean charset, accepts most bytes of the other legacy charsets, so
trying charsets in a fixed order turns such text into unrelated Korean. This
module names another charset only when the text gives strong evidence for it.
It also accepts two accents side by side, as in situação, as one character.
"""

import codecs
import re

HANJA_RE = re.compile(r"[\u4e00-\u9fff\uf900-\ufaff]")
KOREAN_CHAT_RE = re.compile(r"[\t\n\r -~가-힣]*[ㄱ-ㅎㅜㅠㅡ][\t\n\r -~가-힣ㄱ-ㅎㅜㅠㅡ]*")
KANA_RE = re.compile(r"[ぁ-ゖァ-ヶー]")
HALFWIDTH_KATAKANA_RE = re.compile(r"[\uff61-\uff9f]")
# A whole word in lower case, capitalized or in capitals. Reading Cyrillic text
# in the wrong Cyrillic charset swaps the cases.
CYRILLIC_WORD_RE = re.compile(r"(?<![A-Za-zЀ-ӿ])(?:[Ѐ-Я]?[а-ӿ]+|[Ѐ-Я]+)(?![A-Za-zЀ-ӿ])")
COMMON_CYRILLIC_RE = re.compile(r"[абвгдеиклмнопрстузыьяі]", re.IGNORECASE)
CYRILLIC_PUNCTUATION_RE = re.compile(r"[\x00-\x7f\u00a0«»–—‘’“”„…№•]")
HIGH_BYTE_RE = re.compile(rb"[\x80-\xff]")
# Finds a run of non-ASCII characters that does not belong in Latin-1 text. A
# run belongs when it is one character, an accented letter beside a quotation or
# opening mark, or two accented letters inside a word. Windows-1252 adds the
# apostrophe in l’été, and the ellipsis or dash after été. Many other uppercase
# pairs are Korean between Latin letters, as in A와B, so only known ones count. A
# pair may end a word only as in créé, gemäß or averigüé.
NOT_WESTERN_RE = re.compile(
    r"""(?<![\x80-\xff])(?!
        (?:
            [\x80-\xff]
            |(?<![0-9A-Za-z])[¡¿«][ÁÉÍÓÚáéíóú](?=[a-z])
            |(?<=[a-z])[à-öø-ÿ]»(?![0-9A-Za-z])
            |[«\xa0][«»\xa0]
            |(?<=[A-Za-z])\x92[\x8c\x9cÀ-ÖØ-öø-ÿ](?=[A-Za-z])
            |(?<=[A-Za-z])[à-öø-ÿ][\x85\x96\x97]
            |(?<=[A-Za-z])[ß-öø-ÿ]{2}(?=[a-z])
            |(?<=[A-Z])(?:ÇÃ(?=O)|ÇÕ(?=E)|[ÖØÜ][ÄÅÆÉÍ](?=[A-Z]))
            |(?<=[a-z])(?:éé|[äöü]ß|ü[éí])(?![A-Za-z])
        )
        (?![\x80-\xff])
    )[\x80-\xff]""",
    re.VERBOSE,
)
# Letters that the Western European languages do not use, except œ, Œ and Ÿ.
LATIN_EXTENDED_RE = re.compile(r"[\u0100-\u024f]")
NOT_KOREAN_WORDS_RE = re.compile(r"[^\x00-\x7f가-힣]|[A-Za-z][가-힣]|[가-힣][A-Za-z]")
# Enough text to judge a long body, counted from its first non-ASCII character.
SAMPLE_BYTES = 8192
CONTROL_BYTES = bytes([*range(0x09), 0x0B, 0x0C, *range(0x0E, 0x20), 0x7F])

# Characters that make up most of ordinary text, in charset order.
COMMON_HANGUL = frozenset(
    "가각간감갑강개객거건걸것게겠결경계고공과관교구국군권귀그극근글금급기긴길김까께나난날남내너네녀년노는니다단달담"
    "당대더덕데도동되된될두드든들등디따때또라락란람랑래러럼럽레려력련령로록료루류르른를름리린림립마막만말맞매머먼메"
    "면명모목못무문물미민및바박반받발방배백버번법변별보복본부북분불비사산상새색생서석선설성세션소속송수숙순술스습승"
    "시식신실심십씨아악안않알았앞애야약양어언얼업없었에여역연열영예오온올와완왔외요용우운원월위유육으은을음의이인일"
    "임입있자작잔잘장재저적전절점정제조족존좀종좋주준중즈즉증지직진질집짜째찾채책처천첨청체초총최추축출충취치친카크"
    "키타태터토통투트특파판편평포표품프피필하학한할함합해했행향험현형호혹화확환활회획효후휴"
)
COMMON_HANZI = frozenset(
    "啊唉爱安按暗案吧八把爸白百班搬版伴半帮包薄保抱报杯悲北倍备被本笨比笔彼必边便变表别冰饼病并播伯舶补不部擦材才菜"
    "舱仓草册测叉茶查察拆产场常长唱吵炒城橙成程吃匙池迟丑臭出厨除处穿传船窗床春辞词此次聪从粗村存搭达答打大带代袋担"
    "单但蛋当刀岛导到道德得的灯登等低地第弟递点典电店掉调定订丢东冬动都独读度短队对多朵额饿而儿耳尔二发罚法烦反返犯"
    "饭方房防放非飞费分封风否夫福复付父附该改概盖干感敢刚高稿告哥歌格个各给根更工恭公共狗购够姑顾瓜挂关观管光规轨柜"
    "贵锅国果裹过哈孩海害喊好号喝和何合盒河贺黑很恨红厚候后乎忽湖护互户画划化话坏欢还换黄回悔会婚活伙火或货基机鸡绩"
    "极及急即级几己季寄计记继家加假价嫁间检捡简剪见键件健建将奖讲降交脚角饺教较叫接街节结解姐界借斤金今仅进近尽经警"
    "景静敬镜竟净究久九酒救旧舅就居局拒据句剧觉决绝军开刊看康考烤靠科咳可渴克刻客课空口哭苦库裤筷快宽款况困拉辣来蓝"
    "老乐雷累类冷离理里礼丽历利立力联脸链凉两量亮谅聊疗了料林邻零领另六楼炉路录旅律绿乱略论落络妈麻码马嘛买卖慢忙猫"
    "冒帽么没每美妹门们米秘密面秒民明名命摩末母幕木目拿哪那奶南男难恼呢内能你年鸟您牛怒女暖哦偶怕拍排牌盘判旁胖陪朋"
    "批片漂票频品聘苹平凭瓶屏葡期妻七其齐骑起气汽千签钱前浅歉墙强桥切且亲轻清晴情请秋求区曲取娶趣去权全缺却确裙然让"
    "热人任认扔日肉如入软若三伞扫色沙晒山删闪扇伤商上稍烧勺少摄社设身深神审甚声生师湿十石时什实识使始式世事是释市视"
    "试收手寿售受瘦输叔书鼠术述树束数刷霜双谁水睡税顺说斯思司死四似送搜嗽诉酸虽岁隧孙损索锁所他它她抬台太汤糖倘萄讨"
    "套特疼提题体天添甜条贴铁厅听停挺通同统痛头突土推腿退托袜外完碗晚万王网望忘危为维味胃喂位温文问我握屋无五午物务"
    "西希喜洗系戏细下夏先咸闲险现限相香箱想项像向象消小校笑效些鞋写卸谢薪新心信星形行醒幸性兄修羞许续学雪询鸭呀牙盐"
    "延眼演验羊痒养样药要爷也业叶一医依衣宜姨椅已以亿意义因音阴银印婴应影硬永勇用忧尤由邮油游有友右又幼于余鱼愉雨与"
    "语育预元原援园员远愿院越钥月悦阅云运灾再在暂脏早造则怎曾窄展战站章张丈账招找照者这真针震镇蒸争整正政证支知之职"
    "直植址指止只纸志至制质治中钟终种重周粥猪煮主助住注祝抓装准桌着咨资子自字总走租嘴最罪昨左做作嗯"
)


def _decode(sample: bytes, encoding: str, errors: str = "strict") -> str | None:
    """Decode a sample, dropping a character that its end cuts in half."""
    try:
        return codecs.getincrementaldecoder(encoding)(errors).decode(sample, final=len(sample) < SAMPLE_BYTES)
    except UnicodeDecodeError:
        return None


def _count(characters: frozenset[str], text: str) -> int:
    return sum(char in characters for char in text)


def reads_as_korean_words(payload: bytes, utf8_text: str) -> bool:
    """Whether valid UTF-8 is more likely EUC-KR words, such as 치킨 for ġŲ.

    A body whose accented letters are all Western European stays UTF-8, because
    책 has the bytes of the Swedish word å.
    """
    if utf8_text.isascii() or not LATIN_EXTENDED_RE.search(utf8_text):
        return False
    try:
        korean = payload.decode("euc-kr")
    except UnicodeDecodeError:
        return False
    return not NOT_KOREAN_WORDS_RE.search(korean) and _count(COMMON_HANGUL, korean) > 0


def reads_as_western(payload: bytes) -> bool:
    """Whether every non-ASCII byte fits Latin-1 text in a Western language."""
    return NOT_WESTERN_RE.search(payload.decode("iso-8859-1")) is None


def detect_undeclared_legacy(payload: bytes) -> str | None:
    """Name the legacy charset that the characters of a body identify.

    Returns None when the charset stays uncertain, including for every body that
    reads as Hangul without Hanja; the caller's fallback order then applies.
    """
    if len(payload) - len(payload.translate(None, CONTROL_BYTES)) > 0.3 * len(payload):
        return None

    # Keep one byte before the first high byte, to see if it is a Latin letter.
    start = HIGH_BYTE_RE.search(payload)
    if start is None:
        return None
    sample = payload[max(0, start.start() - 1) :][:SAMPLE_BYTES]

    korean = _decode(sample, "euc-kr")
    if korean is not None and not HANJA_RE.search(korean):
        # The fallback rejects chat such as ㅋㅋㅋ as unreadable.
        return "euc-kr" if KOREAN_CHAT_RE.fullmatch(korean) else None

    # Kana bytes occur in Korean only as rare CP949 extension syllables, and
    # ordinary Hangul reads as half-width katakana.
    japanese = _decode(sample, "cp932")
    if japanese is not None and not HALFWIDTH_KATAKANA_RE.search(japanese):
        letters = sum(char > "\x7f" for char in japanese)
        if len(KANA_RE.findall(japanese)) >= max(3, 0.3 * letters):
            return "cp932"

    # Without Hanja, CP949 text is Korean. With Hanja it can also be Russian or
    # Chinese, so each common Hangul syllable counts against those.
    korean = _decode(sample, "cp949", "replace")
    broken = "\ufffd" in korean
    if not broken and not HANJA_RE.search(korean):
        return None
    korean_evidence = _count(COMMON_HANGUL, korean)

    # Russian words of odd length break CP949; without that sign, ask for more.
    best, best_score = None, korean_evidence + (7 if broken else 10)
    for encoding in ("cp1251", "koi8-r"):
        text = _decode(sample, encoding) or ""
        words = "".join(CYRILLIC_WORD_RE.findall(text))
        common = len(COMMON_CYRILLIC_RE.findall(words))
        stray = len(CYRILLIC_PUNCTUATION_RE.sub("", text)) - len(words)
        score = common - 2 * (len(words) - common) - 10 * stray
        if score >= best_score:
            best, best_score = encoding, score + 1
    if best is not None:
        return best

    chinese = _decode(sample, "gbk")
    if chinese is not None:
        common = _count(COMMON_HANZI, chinese)
        rare = len(HANJA_RE.findall(chinese)) - common
        if 2 * common - rare >= korean_evidence + 10:
            return "gbk"
    return None
