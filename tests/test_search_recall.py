"""Search recall corpus: mail that Gmail or Apple Mail would find.

Every message is invented. It goes through import_email, so it is parsed and
indexed as real mail is, and every query goes through EmailArchive.search.

- RECALL lists searches that must find their message.
- DIFFERENCES lists searches where ownmail deliberately finds less.

Each case names the documented behavior it models, or says that none is
documented. Google Vault searches Gmail messages, and its help page states
matching rules that the Gmail help page leaves out. No page mentions MIME
encodings; those cases expect the decoded text a reader sees to be searchable.
The pages were read on 2026-12-22.
"""

import email
import unicodedata
from email.header import Header
from pathlib import Path

import pytest

from ownmail.archive import EmailArchive
from ownmail.database import ArchiveDatabase

FIXTURES_DIR = Path(__file__).parent / "fixtures"
ACCOUNT = "reader@example.org"

# --- Documented behavior ----------------------------------------------------

GMAIL = "https://support.google.com/mail/answer/7190?hl=en"
VAULT = "https://knowledge.workspace.google.com/vault/search/use-operators-to-refine-a-search-in-vault"
APPLE_MAC = "https://support.apple.com/guide/mail/search-for-emails-mlhlp1003/mac"
APPLE_IPHONE = "https://support.apple.com/guide/iphone/search-for-email-iphb2eab8035/ios"

WILDCARD = (
    f"Vault: a trailing * matches word endings, invit* finds invite and invitation; *ation is unsupported. {VAULT}"
)
EXACT_WORD = (
    f"Gmail: + is needed to match a word exactly, which implies that a plain word also matches its forms. {GMAIL}"
)
PUNCTUATION = f"Vault: punctuation and case are ignored in keywords and phrases. {VAULT}"
NUMBERS = f"Gmail: a dash or space separates numbers, so each part is a number of its own. {GMAIL}"
NON_ENGLISH = f"Vault: non-English words can be searched. Matching inside unspaced text is undocumented. {VAULT}"
FOLDING = "Undocumented: neither Google nor Apple says whether mail search ignores accents or Unicode forms."
SENDER = f"Gmail: from: finds mail from a person or an address. {GMAIL}"
RECIPIENT = f"Vault: to: matches the to, cc and bcc fields. {VAULT}"
DOMAIN = f"Vault: from:*@solarmora.com finds all mail to or from a domain. {VAULT}"
ALL_FIELDS = f"Apple Mail on iPhone searches the address fields, subject, body, documents and links. {APPLE_IPHONE}"
ALT_TEXT = "Undocumented: Gmail found the alt text of images when tried on 2026-12-25."
SUBJECT = f"Gmail: subject: finds a word or phrase in the subject line. {GMAIL}"
FILENAME = f"Gmail: filename: finds attachments by name or type, as in filename:homework.txt and filename:pdf. {GMAIL}"
FILENAME_PARTIAL = f"Vault: filename: supports partial matches and wildcards. {VAULT}"
GROUPING = f"Gmail: parentheses group search terms, and - excludes a term. {GMAIL}"
CC = f"Gmail: cc: finds people in the Cc field. {GMAIL}"
HEADER_SPACE = f"Apple Mail on Mac accepts 'from: Ashley Rico', with a space after the colon. {APPLE_MAC}"

# --- Messages ---------------------------------------------------------------


def message(key, *, subject="Note", sender="someone@example.com", headers="", body="Nothing here.", kind="text/plain"):
    """Build one raw message. Text is UTF-8, and a non-ASCII subject is RFC 2047 encoded."""
    if not subject.isascii():
        subject = Header(subject, "utf-8").encode()
    return (
        f"From: {sender}\nTo: {ACCOUNT}\nSubject: {subject}\nDate: Mon, 1 Jan 2024 10:00:00 +0000\n"
        f"Message-ID: <{key}@example.com>\nMIME-Version: 1.0\nContent-Type: {kind}; charset=utf-8\n{headers}\n{body}\n"
    ).encode()


def with_attachment(key, name, content="AAAA"):
    """Build a message with one attachment, named in the RFC 2231 form."""
    encoded = "".join(f"%{byte:02X}" for byte in name.encode())
    body = (
        "--b\nContent-Type: text/plain\n\nSee attached.\n"
        f"--b\nContent-Type: application/octet-stream\nContent-Disposition: attachment; filename*=UTF-8''{encoded}\n\n"
        f"{content}\n--b--"
    )
    return message(key, kind="multipart/mixed; boundary=b", body=body)


def html(key, body):
    return message(key, kind="text/html", body=body)


MESSAGES = {
    "unrelated": message("unrelated", subject="Garden club", body="Tulips bloom beside the pond."),
    "fixture-html": (FIXTURES_DIR / "html_only.eml").read_bytes(),
    "fixture-qp": (FIXTURES_DIR / "quoted_printable.eml").read_bytes(),
    "fixture-korean": (FIXTURES_DIR / "korean_encoded.eml").read_bytes(),
    "words": message("words", body="Your invitation to the meeting at the university is enclosed with one invoice."),
    "accents": message("accents", body="Zürich, Tiếng Việt, Łódź, Straße, smørrebrød"),
    "unaccented": message("unaccented", body="tieng viet, lodz, strasse, smorrebrod, ελλαδα, все еще"),
    "decomposed": message("decomposed", body=unicodedata.normalize("NFD", "tiếng 보고서 データ")),
    "greek-subject": message("greek-subject", subject="Ελλάδα"),
    "fullwidth": message("fullwidth", subject="ＡＢＣ７８９ ﾃﾞｰﾀ"),
    "halfwidth": message("halfwidth", subject="XYZ456 データ"),
    "signs": message("signs", body="Acme™ widgets, 2½ inches, 40㎡"),
    "japanese": message("japanese", subject="会議資料の送付", body="東京都で契約書を確認します。"),
    "chinese": message("chinese", body="我们明天开会讨论合同。"),
    "korean": message("korean", body="안녕하세요 회의록을 보냅니다"),
    "thai-subject": message("thai-subject", subject="พรุ่งนี้ประชุมที่กรุงเทพ"),
    "khmer": message("khmer", body="សូមអញ្ជើញមកប្រជុំនៅភ្នំពេញ"),
    "asian-name": with_attachment("asian-name", "2024年契約書と見積書.pdf"),
    "korean-name": with_attachment("korean-name", "회의록을첨부.hwp"),
    "thai-name": with_attachment("thai-name", "รายงานประชุม.pdf"),
    "asian-subject": message("asian-subject", subject="关于会议纪要的通知"),
    "korean-subject": message("korean-subject", subject="회의록을 보냅니다"),
    "thai-body": message("thai-body", body="กรุณาส่งใบเสร็จให้ฉันด้วย"),
    "forms": message(
        "forms",
        subject="Booking confirmation",
        sender='"Billing University" <notices@example.com>',
        headers="Cc: Marketing Division <group@example.com>\n",
        body="Payment received. Keyboard analysis: two replies, delayed.",
    ),
    "form-name": with_attachment("form-name", "Meeting invitation.pdf"),
    "greek-body": message("greek-body", body="Το τιμολόγιο επισυνάπτεται"),
    "arabic-body": message("arabic-body", body="الفاتورة مرفقة"),
    "people": message(
        "people",
        sender='"Rivera, Ana" <ana.rivera@mail.shop.example>',
        headers="Cc: Carol Finch <carol.finch@partner.example>, =?UTF-8?Q?Zo=C3=AB_Quill?= <zoe@example.com>\n",
    ),
    "encoded-subject": message(
        "encoded-subject",
        subject="=?UTF-8?Q?R=C3=A9servation?= =?ISO-8859-1?Q?_confirm=E9e?=\n =?UTF-8?B?IOyYiOyVvQ==?=",
    ),
    "qp-wrapped": message(
        "qp-wrapped",
        headers="Content-Transfer-Encoding: quoted-printable\n",
        body="Pick up the pass=\nport =E2=82=AC20",
    ),
    "base64": message("base64", headers="Content-Transfer-Encoding: base64\n", body="V2FycmFudHkgcGFwZXJ3b3Jr"),
    "html-entity": html("html-entity", "<p>Cr&egrave;me&nbsp;br&ucirc;l&eacute;e re<b>cipe</b></p>"),
    "html-minified": html(
        "html-minified",
        "<p>Boarding</p><p>Gate</p><table><tr><td>Seat</td><td>Zone</td></tr></table>"
        "<ul><li>Passport</li><li>Luggage</li></ul>Terminal<br>Lounge",
    ),
    "html-image": html("html-image", '<div>Hello<img src="a.png" alt="Midsummer clearance">everyone</div>'),
    "html-link": html("html-link", '<p><a href="https://parcels.example/track/QX77">Follow your parcel</a></p>'),
    "html-alternative": message(
        "html-alternative",
        kind="multipart/alternative; boundary=b",
        body="--b\nContent-Type: text/plain\n\nView in a browser.\n"
        "--b\nContent-Type: text/html\n\n<p>Your thermostat needs service</p>\n--b--",
    ),
    "spreadsheet": with_attachment("spreadsheet", "Q3-budget_final.v2.xlsx", content="marmalade"),
    "resume": with_attachment("resume", "Résumé Übersicht.pdf"),
    "compound-name": with_attachment("compound-name", "RentalMarch2024.docx"),
    "decomposed-name": with_attachment("decomposed-name", unicodedata.normalize("NFD", "보고서.hwp")),
    "order": message("order", body="Order #113-4567890-1234567 shipped, ref INV_2024-0042/A. Call +1 (555) 010-9999."),
    "url": message("url", body="Details: https://www.tickets.example/orders/view?id=ZX99&lang=en#top"),
    "punctuated": message("punctuated", body="A state-of-the-art R&D lab. You can’t beat 50% off, only $1,299.00!"),
    "dinner": message("dinner", body="Dinner tonight & dancing"),
}


@pytest.fixture(scope="module")
def search(tmp_path_factory):
    """Import the corpus once, and return a search that reports message keys."""
    root = tmp_path_factory.mktemp("recall")
    archive = EmailArchive(root / "archive", {})
    keys = {}
    for key, raw in MESSAGES.items():
        source = root / f"{key}.eml"
        source.write_bytes(raw)
        assert archive.import_email(source, account=ACCOUNT) == "imported"
        message_id = email.message_from_bytes(raw)["Message-ID"]
        keys[ArchiveDatabase.make_email_id(ACCOUNT, f"local:{message_id}")] = key
    return lambda query: {keys[row[0]] for row in archive.search(query)}


# --- Searches ---------------------------------------------------------------


def case(query, key, behavior):
    """One search, the message it concerns, and the behavior it models."""
    return pytest.param(query, key, behavior, id=f"{key}: {query}")


RECALL = [
    # Word prefixes and word forms
    case("invit*", "words", WILDCARD),
    case("invoices", "words", EXACT_WORD),
    case("invitati*", "words", WILDCARD),
    case("meetin*", "words", WILDCARD),
    case("subject:confirmatio*", "forms", WILDCARD),
    case("from:universi*", "forms", WILDCARD),
    case("to:marketin*", "forms", WILDCARD),
    case("attachment:invitati*", "form-name", WILDCARD),
    case("pay*", "forms", WILDCARD),
    case("key*", "forms", WILDCARD),
    case("analys*", "forms", WILDCARD),
    case("reply*", "forms", EXACT_WORD),
    # Case, accents and Unicode forms
    case("INVITATION", "words", PUNCTUATION),
    case("cafe", "fixture-qp", FOLDING),
    case("INVOICÉ", "words", FOLDING),
    case("zurich", "accents", FOLDING),
    case("tiếng", "accents", FOLDING),
    case("tieng", "accents", FOLDING),
    case("lodz", "accents", FOLDING),
    case("tiếng", "unaccented", FOLDING),
    case("Łódź", "unaccented", FOLDING),
    case("Straße", "unaccented", FOLDING),
    case("smørrebrød", "unaccented", FOLDING),
    case("Ελλάδα", "unaccented", FOLDING),
    case("ещё", "unaccented", FOLDING),
    case("strasse", "accents", FOLDING),
    case("smorrebrod", "accents", FOLDING),
    case("ελλαδα", "greek-subject", FOLDING),
    case("abc789", "fullwidth", FOLDING),
    case("データ", "fullwidth", FOLDING),
    case("ＸＹＺ４５６", "halfwidth", FOLDING),
    case("ﾃﾞｰﾀ", "halfwidth", FOLDING),
    case("tiếng", "decomposed", FOLDING),
    case("보고서", "decomposed", FOLDING),
    case("データ", "decomposed", FOLDING),
    case(unicodedata.normalize("NFD", "보냅니다"), "korean", FOLDING),
    case("acme", "signs", FOLDING),
    case("Acme™", "signs", FOLDING),
    case('"Acme widgets"', "signs", FOLDING),
    case('"2 1/2"', "signs", FOLDING),
    case("40", "signs", FOLDING),
    case("attachment:보고서", "decomposed-name", FOLDING),
    # Unspaced scripts, and scripts beyond Latin
    case("会議資料の送付", "japanese", NON_ENGLISH),
    case("東京*", "japanese", NON_ENGLISH),
    case("보냅니다", "korean", NON_ENGLISH),
    case("資料", "japanese", NON_ENGLISH),
    case("契約書", "japanese", NON_ENGLISH),
    case("合同", "chinese", NON_ENGLISH),
    case("회의록", "korean", NON_ENGLISH),
    case("ประชุม", "thai-subject", NON_ENGLISH),
    case("会议", "asian-subject", NON_ENGLISH),
    case("subject:회의록", "korean-subject", NON_ENGLISH),
    case("ใบเสร็จ", "thai-body", NON_ENGLISH),
    case("ប្រជុំ", "khmer", NON_ENGLISH),
    case("attachment:契約書", "asian-name", NON_ENGLISH),
    case("attachment:見積*", "asian-name", NON_ENGLISH),
    case("attachment:회의록", "korean-name", NON_ENGLISH),
    case("attachment:ประชุม", "thai-name", NON_ENGLISH),
    case('"회의록을 보냅니다"', "korean", NON_ENGLISH),
    case("τιμολόγιο", "greek-body", NON_ENGLISH),
    case("الفاتورة", "arabic-body", NON_ENGLISH),
    # Sender and recipient names and partial addresses
    case("from:rivera", "people", SENDER),
    case('from:"Rivera, Ana"', "people", SENDER),
    case("from:ANA.RIVERA@mail.shop.example", "people", SENDER),
    case("from:ana.rivera", "people", SENDER),
    case("from:shop.example", "people", SENDER),
    case("from:*@mail.shop.example", "people", DOMAIN),
    case("rivera", "people", ALL_FIELDS),
    case("to:finch", "people", RECIPIENT),
    case("to:carol.finch@partner.example", "people", RECIPIENT),
    case("to:carol.finch", "people", RECIPIENT),
    case("to:@partner.example", "people", DOMAIN),
    case("to:*@partner.example", "people", DOMAIN),
    case("to:zoë", "people", RECIPIENT),
    # RFC 2047 subjects
    case('subject:"réservation confirmée"', "encoded-subject", SUBJECT),
    case("subject:예약", "encoded-subject", SUBJECT),
    # Quoted-printable and base64 bodies
    case("passport", "qp-wrapped", ALL_FIELDS),
    case("warranty", "base64", ALL_FIELDS),
    # HTML bodies
    case("italic", "fixture-html", ALL_FIELDS),
    case('"crème brûlée"', "html-entity", ALL_FIELDS),
    case("recipe", "html-entity", ALL_FIELDS),
    case("parcel", "html-link", ALL_FIELDS),
    case("clearance", "html-image", ALT_TEXT),
    case("hello", "html-image", ALT_TEXT),
    case("everyone", "html-image", ALT_TEXT),
    case("boarding", "html-minified", ALL_FIELDS),
    case("zone", "html-minified", ALL_FIELDS),
    case("luggage", "html-minified", ALL_FIELDS),
    case("lounge", "html-minified", ALL_FIELDS),
    case("thermostat", "html-alternative", ALL_FIELDS),
    # Attachment names
    case("filename:Q3-budget_final.v2.xlsx", "spreadsheet", FILENAME),
    case("filename:xlsx", "spreadsheet", FILENAME),
    case("attachment:budget", "spreadsheet", FILENAME_PARTIAL),
    case("budget", "spreadsheet", ALL_FIELDS),
    case("filename:übersicht", "resume", FILENAME),
    case("filename:rental*", "compound-name", FILENAME_PARTIAL),
    # Tokens with punctuation
    case("113-4567890-1234567", "order", NUMBERS),
    case("4567890", "order", NUMBERS),
    case("#113", "order", PUNCTUATION),
    case("INV_2024-0042/A", "order", PUNCTUATION),
    case("shipped,", "order", PUNCTUATION),
    case("https://www.tickets.example/orders/view?id=ZX99&lang=en#top", "url", PUNCTUATION),
    case("tickets.example/orders", "url", PUNCTUATION),
    case("zx99", "url", PUNCTUATION),
    case("state-of-the-art", "punctuated", PUNCTUATION),
    case("state of the art", "punctuated", PUNCTUATION),
    case("R&D", "punctuated", PUNCTUATION),
    case("can't", "punctuated", PUNCTUATION),
    case("50%", "punctuated", PUNCTUATION),
    case("$1,299.00", "punctuated", PUNCTUATION),
    case("dinner & dancing", "dinner", PUNCTUATION),
    case("(555) 010-9999", "order", PUNCTUATION),
    case("dinner (tonight OR film)", "dinner", GROUPING),
    case("-film dinner", "dinner", GROUPING),
]


@pytest.mark.parametrize("query,key,behavior", RECALL)
def test_search_finds_message(search, query, key, behavior):
    found = search(query)
    assert key in found, behavior
    assert "unrelated" not in found


DIFFERENCES = [
    # A prefix needs its *, as in Vault. Matching every prefix would bury exact words.
    case("invoi", "words", WILDCARD),
    case("*voice", "words", WILDCARD),
    # A name written as one word is one token. A search from its start works with *.
    case("filename:march", "compound-name", FILENAME_PARTIAL),
    # Only attachment names are indexed. Reading contents needs format-specific dependencies.
    case("marmalade", "spreadsheet", ALL_FIELDS),
    # Link text is indexed. Link targets are not, to keep tracking tokens out of results.
    case("QX77", "html-link", ALL_FIELDS),
    # Cc and Bcc share the recipients index column, so to: covers both. The parse error names to:.
    case("cc:finch", "people", CC),
    # A space ends the value. The parse error tells the user, who can write from:"Ana Rivera".
    case("from: rivera", "people", HEADER_SPACE),
]


@pytest.mark.parametrize("query,key,behavior", DIFFERENCES)
def test_intended_difference(search, query, key, behavior):
    """Pin where ownmail finds less, so that a change in behavior is a decision."""
    assert key not in search(query), behavior
