"""Email parser for extracting searchable content from .eml files."""

import base64
import codecs
import email
import email.utils
import html
import re
from email.errors import MessageDefect
from email.message import EmailMessage, Message
from email.policy import default as email_policy
from pathlib import Path
from typing import NamedTuple

from lxml import html as lxml_html

from ownmail.attachment_text import HTML, PDF, TEXT, kind_of
from ownmail.charsets import codec_name, decode_bytes
from ownmail.legacy_charset import detect_undeclared_legacy, reads_as_korean_words, reads_as_western
from ownmail.threads import derive_thread_inputs

# Regex to extract charset from HTML meta tag
HTML_CHARSET_RE = re.compile(
    r'<meta[^>]+charset\s*=\s*["\']?([a-zA-Z0-9_-]+)',
    re.IGNORECASE,
)

# Charset aliases for various encodings
CHARSET_ALIASES = {
    "ks_c_5601-1987": "cp949",
    "ks_c_5601": "cp949",
    "euc-kr": "euc-kr",
    "euc_kr": "euc-kr",
    "gb2312": "gb2312",
    "gbk": "gbk",
    "big5": "big5",
    "shift_jis": "shift_jis",
    "euc-jp": "euc-jp",
}

# Encoding groups for smart detection
# Maps byte range patterns to likely encodings
ENCODING_FAMILIES = [
    # (name, encodings_to_try, validation_func)
    ("cjk", ["utf-8", "cp949", "euc-kr", "gb2312", "gbk", "big5", "shift_jis", "euc-jp"], None),
]

# Pre-compiled regex patterns for performance
WHITESPACE_RE = re.compile(r"\s+")
NON_ASCII_DATE_PREFIX_RE = re.compile(r"^[^\x00-\x7F]+,?\s*")
NUMERIC_DATE_RE = re.compile(r"(\d{1,2})\s+(\d{1,2})\s+(\d{2,4})\s+(\d{1,2}):(\d{2}):(\d{2})\s*([+-]?\d{1,4})?")
# Excluding "<" and accepting an unclosed element keep repeated tags from being
# scanned to the end of the text each time.
STYLE_TAG_RE = re.compile(r"<style[^<>]*>.*?(?:</style>|\Z)", re.DOTALL | re.IGNORECASE)
SCRIPT_TAG_RE = re.compile(r"<script[^<>]*>.*?(?:</script>|\Z)", re.DOTALL | re.IGNORECASE)
HTML_TAG_RE = re.compile(r"<[^<>]+>")
# Start of an image tag, up to its alt text. Matching the rest of the tag would
# take quadratic time on one that never closes.
IMAGE_ALT_RE = re.compile(r"""<img(?=\s)[^<>]*?\salt\s*=\s*(?:"([^"<>]*)"|'([^'<>]*)')""", re.IGNORECASE)
CONDITIONAL_COMMENT = "<!--[if"  # Outlook-only HTML
BRACKETED_LINK_RE = re.compile(r"<(https?://[^<>\s]+|[^<>\s@]+@[^<>\s@]+)>")
# Start of a tag that a browser shows as a break between words
BLOCK_TAG_RE = re.compile(
    r"<(?=/?(?:address|article|aside|blockquote|body|br|button|caption|center|dd|details|dialog|dir|div|dl|dt|fieldset"
    r"|figcaption|figure|footer|form|h[1-6]|header|hr|legend|li|main|menu|nav|ol|option|p|pre|section|summary|table"
    r"|tbody|td|tfoot|th|thead|tr|ul)[\s/>])",
    re.IGNORECASE,
)
CONTROL_CHARACTER_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# Control characters other than those of text files: form feed, end of file, escape and the separators \x1c-\x1f
BINARY_CHARACTER_RE = re.compile(r"[\x00-\x08\x0e-\x19\x7f]")
WORDS_RE = re.compile(r"\S[ \t]+\S")
UUENCODE_BEGIN_RE = re.compile(r"^begin [0-7]{3,4} ", re.MULTILINE)
PDF_OBJECT_RE = re.compile(rb"[\r\n][ \t\f\0]*\d+[\s\0]+\d+[\s\0]+obj\b")
NOT_UTF8_CONTINUATION_BYTES = bytes(b for b in range(256) if not 0x80 <= b <= 0xBF)
ASCII_AND_HANGUL_RE = re.compile(r"[\x00-\x7f가-힣]*")

# Charset mapping for known aliases (used in charset detection)
CHARSET_MAP = {
    "ks_c_5601-1987": "cp949",
    "ks_c_5601": "cp949",
    "ks_c_5601_1987": "cp949",
    "euc-kr": "cp949",  # Treat EUC-KR as CP949 (superset)
}

# Default encoding fallback chain for CJK and Cyrillic support
DEFAULT_ENCODING_CHAIN = [
    "utf-8",
    "cp949",
    "euc-kr",
    "gb2312",
    "shift_jis",
    "cp1251",
    "koi8-r",  # Russian/Cyrillic
    "iso-8859-1",
]


def replace_surrogates(text: str) -> str:
    """Replace unpaired surrogates, which neither UTF-8 nor SQLite can store.

    Charsets such as UTF-7 and unicode_escape can produce them. A pair becomes
    the character it stands for.
    """
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


# Python's structured header parsers take time quadratic in the length of some
# values. 500 ordinary recipients fill about 20,000 characters, which the
# readers here also handle as raw text.
MAX_PARSED_HEADER_LENGTH = 4096


def _parse_header(name: str, value: str) -> str:
    """Parse a header, or return its raw text when it is too long or invalid.

    Python raises when a value decodes to a surrogate outside U+DC80 to U+DCFF.
    Reading a part's type or disposition would then raise too.
    """
    if len(value) <= MAX_PARSED_HEADER_LENGTH:
        try:
            return email_policy.header_factory(name, value)
        except Exception:
            pass
    # Raw bytes become U+FFFD, as in the headers Python does parse.
    return value.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


# Python reads and writes nested parts with up to five calls for each level, and
# raises RecursionError at 1,000 calls.
MAX_PARSED_DEPTH = 100

# Ordinary mail has far fewer parts. Each one takes time even if it is empty.
MAX_MIME_PARTS = 1000


class TooManyPartsDefect(MessageDefect):
    """Parsing stopped at MAX_MIME_PARTS, so the message lacks its later parts."""


class _TooManyParts(Exception):
    """Stops Python's parser at MAX_MIME_PARTS."""


class _ReadableMessage(EmailMessage):
    """A message with bounded nesting, whose RFC 2231 parameters may name any charset."""

    depth = 0

    def attach(self, payload):
        """Add a part and record its depth, which the parser needs before it reads the part."""
        payload.depth = self.depth + 1
        super().attach(payload)

    def get_content_type(self):
        """Return the type, or that of an opaque file for a container at MAX_PARSED_DEPTH.

        Python's parser then keeps the source of the container as its contents.
        """
        content_type = super().get_content_type()
        if self.depth >= MAX_PARSED_DEPTH and content_type.startswith(("multipart/", "message/")):
            return "application/octet-stream"
        return content_type

    def get_param(self, param, failobj=None, header="content-type", unquote=True):
        """Return a parameter as text when Python cannot decode it.

        Python decodes the boundary, charset and file name that this returns,
        and handles only a LookupError.
        """
        value = super().get_param(param, failobj, header, unquote)
        if isinstance(value, tuple):
            charset, _, text = value
            if decode_bytes(text.encode("raw-unicode-escape"), charset or "us-ascii", "replace") is None:
                return text
        return value


# The policy for every message that is read for display or indexing
MESSAGE_POLICY = email_policy.clone(header_factory=_parse_header, message_factory=_ReadableMessage)


def parse_message(raw: bytes) -> EmailMessage:
    """Parse a message for display or indexing, up to MAX_MIME_PARTS parts.

    A message with more parts has a TooManyPartsDefect.
    """
    created = []

    def create(policy):
        # Python also makes one message to test this function.
        if len(created) > MAX_MIME_PARTS:
            raise _TooManyParts
        created.append(_ReadableMessage(policy))
        return created[-1]

    try:
        return email.message_from_bytes(raw, create, policy=MESSAGE_POLICY)
    except _TooManyParts:
        if created[-1].get_payload() is None:
            created[-1].set_payload("")  # A container whose first part was one too many
        message = next(message for message in created if message.is_multipart())
        message.defects.append(TooManyPartsDefect())
        return message


def _detect_charset(raw_bytes: bytes, declared_charset: str = None) -> str:
    """Detect the best charset to decode raw bytes.

    Encapsulates the fallback chain logic for charset detection.

    Args:
        raw_bytes: Raw bytes to decode
        declared_charset: Charset declared in headers (may be wrong)

    Returns:
        Best charset string to use for decoding
    """
    # Normalize and map declared charset
    if declared_charset:
        declared_lower = declared_charset.lower()
        # Handle unknown/invalid charset declarations
        if declared_lower in ("unknown", "unknown-8bit"):
            declared_charset = None
        else:
            declared_charset = CHARSET_MAP.get(declared_lower, declared_charset)

    # Build encoding chain with declared charset first if provided
    encodings_to_try = []
    if declared_charset:
        encodings_to_try.append(declared_charset)
    encodings_to_try.extend(enc for enc in DEFAULT_ENCODING_CHAIN if enc not in encodings_to_try)

    # Try each encoding, return first that decodes cleanly
    for enc in encodings_to_try:
        decoded = decode_bytes(raw_bytes, enc)
        # Check for replacement characters (decoding failed)
        if decoded is not None and "\ufffd" not in decoded:
            return enc

    # Fallback to UTF-8 with replacement
    return "utf-8"


def _decode_grouped_rfc2047_parts(parts: list, fallback_charset: str = None) -> str:
    """Decode RFC 2047 encoded-word parts, handling split multi-byte characters.

    Groups adjacent same-charset encoded-words to handle malformed emails
    that split multi-byte characters across encoded-words.

    Args:
        parts: List of (content, charset) tuples from email.header.decode_header()
        fallback_charset: Charset to try if declared charset fails

    Returns:
        Decoded string
    """
    if not parts:
        return ""

    # Group adjacent same-charset encoded-words to handle split multi-byte chars
    grouped_parts = []
    for content, charset in parts:
        # Normalize charset for comparison
        norm_charset = charset.lower() if charset else None

        if (
            grouped_parts
            and isinstance(content, bytes)
            and isinstance(grouped_parts[-1][0], bytes)
            and grouped_parts[-1][1] == norm_charset
        ):
            # Same charset as previous, concatenate bytes
            grouped_parts[-1] = (grouped_parts[-1][0] + content, norm_charset)
        else:
            grouped_parts.append((content, norm_charset))

    # Decode each grouped part
    decoded_parts = []
    for content, charset in grouped_parts:
        if isinstance(content, bytes):
            # Determine best charset
            declared_enc = CHARSET_MAP.get(charset, charset) if charset else None

            # Handle 'unknown' charset
            if declared_enc and declared_enc.lower() in ("unknown", "unknown-8bit"):
                declared_enc = None

            # Build encoding chain
            encodings_to_try = []
            if declared_enc:
                encodings_to_try.append(declared_enc)
            if fallback_charset and fallback_charset not in encodings_to_try:
                encodings_to_try.append(fallback_charset)
            encodings_to_try.extend(enc for enc in DEFAULT_ENCODING_CHAIN if enc not in encodings_to_try)

            decoded = None
            for enc in encodings_to_try:
                decoded = decode_bytes(content, enc)
                if decoded is not None and "\ufffd" not in decoded:
                    break
                decoded = None

            if decoded is None:
                decoded = content.decode("utf-8", errors="replace")
            decoded_parts.append(decoded)
        else:
            decoded_parts.append(str(content))

    return "".join(decoded_parts)


def _validate_decoded_text(text: str, min_readable_ratio: float = 0.7) -> bool:
    """Check if decoded text looks like valid readable content.

    Args:
        text: Decoded text to validate
        min_readable_ratio: Minimum ratio of readable characters

    Returns:
        True if text appears to be valid readable content
    """
    if not text:
        return False

    # Check for replacement characters (decoding failed)
    if "\ufffd" in text:
        return False

    # Count readable vs unreadable characters
    readable = 0
    total = 0

    for char in text[:1000]:  # Sample first 1000 chars
        code = ord(char)
        total += 1

        # Consider readable:
        # - ASCII printable (0x20-0x7E)
        # - Common whitespace (tab, newline, carriage return)
        # - Latin extended (0x80-0xFF) - accented chars
        # - Cyrillic (U+0400-U+04FF), including Windows-1251 letters
        # - Zero-width characters (U+200B-U+200D, U+FEFF) - used in emails
        # - CJK characters (Chinese, Japanese, Korean)
        #   - CJK Unified Ideographs: U+4E00-U+9FFF
        #   - Hangul Syllables: U+AC00-U+D7AF
        #   - Hangul Jamo: U+1100-U+11FF
        #   - Hiragana: U+3040-U+309F
        #   - Katakana: U+30A0-U+30FF
        # - Common punctuation and symbols

        if (
            0x20 <= code <= 0x7E  # ASCII printable
            or code in (0x09, 0x0A, 0x0D)  # tab, newline, CR
            or 0x80 <= code <= 0xFF  # Latin extended
            or 0x0400 <= code <= 0x04FF  # Cyrillic
            # Hidden preview padding must not force a different charset.
            or code in (0x2007, 0x034F)  # Figure space / combining grapheme joiner
            or 0x200B <= code <= 0x200D  # Zero-width space/non-joiner/joiner
            or code == 0xFEFF  # BOM / zero-width no-break space
            or code == 0x00AD  # Soft hyphen
            or code == 0x2060  # Word joiner
            or 0x4E00 <= code <= 0x9FFF  # CJK Unified Ideographs
            or 0xAC00 <= code <= 0xD7AF  # Hangul Syllables
            or 0x1100 <= code <= 0x11FF  # Hangul Jamo
            or 0x3040 <= code <= 0x309F  # Hiragana
            or 0x30A0 <= code <= 0x30FF  # Katakana
            or 0x3000 <= code <= 0x303F  # CJK Punctuation
            or 0xFF00 <= code <= 0xFFEF
        ):  # Fullwidth forms
            readable += 1

    if total == 0:
        return True  # Empty is fine

    return (readable / total) >= min_readable_ratio


# The UTF-16 mark is the start of the UTF-32 one, so that one comes first
BYTE_ORDER_MARKS = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)


def _try_decode(payload: bytes, encoding: str, *, declared: bool = False) -> str | None:
    """Try to decode payload with given encoding and validate result.

    Returns decoded text if successful and valid, None otherwise. Latin-1 is
    read as Windows-1252, as browsers do, unless a byte has no meaning there.
    """
    decoded = decode_bytes(payload, encoding)
    if decoded is None:
        return None
    name = codec_name(encoding)
    if declared and (name == "utf-8" or (b"\0" in payload and name.startswith(("utf-16", "utf-32")))):
        # Text in another charset rarely decodes as strict UTF-8, so a
        # declaration that does is right in any script. The same holds for
        # UTF-16 and UTF-32 with zero bytes, which their spaces and line ends
        # have. Only control characters still count as unreadable.
        sample = decoded[:1000]
        return decoded if len(CONTROL_CHARACTER_RE.findall(sample)) <= 0.3 * len(sample) else None
    # Strict UTF-8 proves U+FFFD came from the source bytes. Count it as
    # readable while still rejecting surrounding control-character garbage.
    validation_text = decoded
    if name == "utf-8":
        validation_text = decoded.replace("\ufffd", " ")
    if not _validate_decoded_text(validation_text):
        return None
    if name == "iso8859-1":
        try:
            return payload.decode("cp1252")
        except UnicodeDecodeError:
            pass
    return replace_surrogates(decoded)


def _try_undeclared_utf8(payload: bytes) -> str | None:
    """Decode a body as UTF-8 when nothing reliable declares it.

    A few legacy bytes can also be valid UTF-8 by coincidence, so text that
    _validate_decoded_text rejects needs three continuation bytes. Some Korean
    words, such as 치킨 in EUC-KR, are valid UTF-8 at any length.
    """
    text = _try_decode(payload, "utf-8")
    if text is not None:
        return text
    if len(payload.translate(None, NOT_UTF8_CONTINUATION_BYTES)) < 3:
        return None
    text = _try_decode(payload, "utf-8", declared=True)
    if text is None or ASCII_AND_HANGUL_RE.fullmatch(payload.decode("euc-kr", errors="replace")):
        return None
    return text


def _decode_body(payload: bytes, header_charset: str | None, *, is_html: bool = False) -> str:
    """Select the same body charset for display and indexing.

    Declarations win when they decode cleanly, except Latin-1: prefer UTF-8
    when the entire payload is readable, strict UTF-8. Otherwise retain
    Latin-1. Bytes valid in both encodings are inherently ambiguous; this rule
    favors UTF-8.
    Other declared legacy encodings retain their precedence. Undeclared legacy
    text is Korean or Western unless its characters show another charset.
    A UTF-16 or UTF-32 byte order mark comes before any declaration.
    """
    for mark, charset in BYTE_ORDER_MARKS:
        if payload.startswith(mark) and (marked := decode_bytes(payload, charset)) is not None:
            return replace_surrogates(marked)

    declarations = [header_charset] if header_charset else []
    if is_html:
        match = HTML_CHARSET_RE.search(payload[:2048].decode("latin-1"))
        if match:
            declarations.append(match.group(1))

    for declaration in declarations:
        charset = CHARSET_ALIASES.get(declaration.lower(), declaration)
        if codec_name(charset) == "iso8859-1":
            result = _try_undeclared_utf8(payload)
            if result is not None:
                return result
        result = _try_decode(payload, charset, declared=True)
        if result is not None:
            return result

    result = _try_undeclared_utf8(payload)
    if result is not None and not reads_as_korean_words(payload, result):
        return result
    charset = detect_undeclared_legacy(payload)
    if charset is not None:
        try:
            return payload.decode(charset)
        except UnicodeDecodeError:
            pass
    encodings = []
    # Recover short EUC-KR bodies without letting codecs such as CP949 or
    # GBK consume a Western accent and the ASCII letter after it. Retain the
    # broader CJK fallback's threshold, counting beyond long ASCII preambles.
    high_bytes = 0 if reads_as_western(payload) else sum(byte >= 0x80 for byte in payload)
    if high_bytes > 10:
        encodings.extend(["cp949", "euc-kr", "gb2312", "gbk", "big5", "shift_jis", "euc-jp"])
    elif high_bytes:
        encodings.append("euc-kr")
    encodings.append("iso-8859-1")
    for encoding in encodings:
        result = _try_decode(payload, encoding)
        if result is not None:
            return result
    return payload.decode("utf-8", errors="replace")


def parse_html(text: str, *, hide_titles: bool = True):
    """Parse decoded HTML with lxml and return its html element without hidden text.

    lxml refuses a string that starts with an XML encoding declaration, so a
    space comes first. After a byte order mark, the page title would count as
    body text. Other text before a title does the same, so titles are listed.
    """
    tree = lxml_html.document_fromstring(" " + text.replace("\ufeff", " "))
    # Emptying an element keeps the text after it in place. Removing many of
    # them takes quadratic time, and drop_tree() fails on control characters.
    for element in list(tree.iter("head", "style", "script", "noscript", *(["title"] if hide_titles else []))):
        element.clear(keep_tail=True)
    return tree


class EmailParser:
    """Parse .eml files for indexing. Handles malformed emails gracefully."""

    @staticmethod
    def _sanitize_header(value: str) -> str:
        """Remove CR/LF and other problematic chars from header values."""
        if not value:
            return ""
        # Replace CR/LF with space, collapse multiple spaces
        result = replace_surrogates(value).replace("\r", " ").replace("\n", " ")
        result = WHITESPACE_RE.sub(" ", result)
        return result.strip()

    @staticmethod
    def _extract_raw_header(content: bytes, header_name: str, charset: str = None) -> str:
        """Extract a header directly from raw email bytes.

        This is used when the email library corrupts non-ASCII headers.
        """
        header_prefix = f"{header_name}:".encode("ascii")
        header_prefix_lower = header_prefix.lower()

        lines = content.split(b"\r\n")
        if len(lines) == 1:
            lines = content.split(b"\n")

        value_lines = []
        in_header = False

        for line in lines:
            if line == b"":
                break  # End of headers

            if line.lower().startswith(header_prefix_lower):
                in_header = True
                value_lines.append(line[len(header_prefix) :].strip())
            elif in_header and line.startswith((b" ", b"\t")):
                # Continuation line
                value_lines.append(line.strip())
            elif in_header:
                break  # Next header

        if not value_lines:
            return ""

        raw_value = b" ".join(value_lines)

        # Try to decode with various charsets
        charsets = ["utf-8", "cp949", "euc-kr", "iso-8859-1"]
        if charset:
            # Map well-known charset aliases
            charset_map = {
                "ks_c_5601-1987": "cp949",
                "ks_c_5601": "cp949",
                "ks_c_5601_1987": "cp949",
            }
            mapped = charset_map.get(charset.lower(), charset)
            if mapped not in charsets:
                charsets.insert(0, mapped)
            else:
                charsets.remove(mapped)
                charsets.insert(0, mapped)

        for enc in charsets:
            decoded = decode_bytes(raw_value, enc)
            # Check if it decoded cleanly (no replacement chars)
            if decoded is not None and "\ufffd" not in decoded:
                return decoded

        return raw_value.decode("utf-8", errors="replace")

    @staticmethod
    def _decode_header_value(raw_value, fallback_charset: str = None) -> str:
        """Decode a header value, handling various encodings.

        Args:
            raw_value: The raw header value (str or bytes)
            fallback_charset: Charset to try if standard decoding fails
        """
        from email.header import decode_header

        if not raw_value:
            return ""

        # Check for RFC 2047 encoded strings first - they always need decoding
        if isinstance(raw_value, str) and ("=?" in raw_value and "?=" in raw_value):
            try:
                parts = decode_header(raw_value)
                return _decode_grouped_rfc2047_parts(parts, fallback_charset)
            except Exception:
                pass

        # If already a clean string without encoding issues, return it
        if isinstance(raw_value, str):
            # Check if it looks like it has encoding issues (replacement chars)
            has_issues = "\ufffd" in raw_value or "�" in raw_value
            if not has_issues:
                return raw_value

        # Try direct decoding with common charsets
        if isinstance(raw_value, bytes):
            best_charset = _detect_charset(raw_value, fallback_charset)
            return raw_value.decode(best_charset, errors="replace")

        # For strings with encoding issues, try re-encoding and decoding
        if isinstance(raw_value, str) and ("\ufffd" in raw_value or "�" in raw_value):
            # Try to recover by encoding to latin-1 and decoding as Korean
            try:
                raw_bytes = raw_value.encode("latin-1", errors="replace")
                best_charset = _detect_charset(raw_bytes, fallback_charset)
                decoded = decode_bytes(raw_bytes, best_charset)
                if decoded is not None and "\ufffd" not in decoded:
                    return decoded
            except Exception:
                pass

        return str(raw_value) if raw_value else ""

    @staticmethod
    def _safe_get_header(
        msg,
        header_name: str,
        fallback_charset: str = None,
        raw_content: bytes = None,
    ) -> str:
        """Safely extract a header, handling encoding errors.

        Args:
            msg: Parsed email message
            header_name: Name of header to extract
            fallback_charset: Charset to try for decoding
            raw_content: Raw email bytes for fallback extraction
        """
        try:
            val = msg.get(header_name, "") or ""

            # Convert header objects to string
            val_str = str(val) if val else ""

            # Check for replacement characters
            has_issues = "\ufffd" in val_str

            # If the raw value has encoding corruption, try extracting directly from bytes first
            # This handles cases where the email library corrupts split multi-byte chars
            if raw_content and has_issues:
                raw_decoded = EmailParser._extract_raw_header(raw_content, header_name, fallback_charset)
                if raw_decoded and "\ufffd" not in raw_decoded:
                    # If raw extraction returned RFC 2047 encoded string, decode it
                    if "=?" in raw_decoded and "?=" in raw_decoded:
                        raw_decoded = EmailParser._decode_header_value(raw_decoded, fallback_charset)
                    if "\ufffd" not in raw_decoded:
                        return EmailParser._sanitize_header(raw_decoded)

            decoded = EmailParser._decode_header_value(val, fallback_charset)
            result = EmailParser._sanitize_header(decoded)

            return result
        except Exception:
            # If header parsing fails completely, try raw extraction
            if raw_content:
                try:
                    raw_decoded = EmailParser._extract_raw_header(raw_content, header_name, fallback_charset)
                    if "=?" in raw_decoded and "?=" in raw_decoded:
                        raw_decoded = EmailParser._decode_header_value(raw_decoded, fallback_charset)
                    if raw_decoded:
                        return EmailParser._sanitize_header(raw_decoded)
                except Exception:
                    pass
            return ""

    @staticmethod
    def _normalize_date(date_str: str) -> str:
        """Normalize a date string to a standard format.

        Handles:
        - Korean/garbled weekday names
        - Numeric month format (DD M YYYY instead of DD Mon YYYY)
        """
        if not date_str:
            return ""

        from datetime import datetime

        # Try standard parsing first
        try:
            parsed_date = email.utils.parsedate_to_datetime(date_str)
            return parsed_date.strftime("%a, %d %b %Y %H:%M:%S %z")
        except Exception:
            pass

        # Remove non-ASCII prefix (Korean/garbled weekday)
        cleaned = NON_ASCII_DATE_PREFIX_RE.sub("", date_str)

        # Try parsing the cleaned version
        try:
            parsed_date = email.utils.parsedate_to_datetime(cleaned)
            return parsed_date.strftime("%a, %d %b %Y %H:%M:%S %z")
        except Exception:
            pass

        # Try parsing numeric month format: "DD M YY(YY) H:MM:SS +Z(ZZZ)"
        # Handles: 2 or 4 digit year, 1-4 digit timezone
        match = NUMERIC_DATE_RE.match(cleaned)
        if match:
            day, month, year, hour, minute, second = [int(x) for x in match.groups()[:6]]
            tz_str = match.group(7) or "+0000"

            # Expand 2-digit year to 4-digit
            if year < 100:
                year = 2000 + year if year < 50 else 1900 + year

            # Normalize timezone ("+9" -> "+0900", "+530" -> "+0530", "+0900" stays)
            tz_str = tz_str.lstrip("+")
            if tz_str.startswith("-"):
                tz_sign = -1
                tz_str = tz_str[1:]
            else:
                tz_sign = 1

            # Handle short timezone formats:
            # 1-2 digits = hours only (9 -> 0900, 12 -> 1200)
            # 3-4 digits = HHMM format (530 -> 0530, 0900 -> 0900)
            if len(tz_str) <= 2:
                tz_hours = int(tz_str)
                tz_mins = 0
            else:
                tz_str = tz_str.zfill(4)
                tz_hours = int(tz_str[:2])
                tz_mins = int(tz_str[2:4])

            try:
                from datetime import timedelta, timezone

                tz = timezone(timedelta(hours=tz_sign * tz_hours, minutes=tz_sign * tz_mins))
                dt = datetime(year, month, day, hour, minute, second, tzinfo=tz)
                return dt.strftime("%a, %d %b %Y %H:%M:%S %z")
            except Exception:
                pass

        # Return original if all parsing fails
        return date_str

    @staticmethod
    def _extract_date_from_received(msg) -> str:
        """Extract date from Received header when Date header is missing."""
        try:
            # Get the first (most recent) Received header
            received = msg.get("Received", "")
            if not received:
                return ""

            # Received header format: ... ; <date>
            if ";" in received:
                date_part = received.split(";")[-1].strip()
                # Try to parse it
                try:
                    parsed = email.utils.parsedate_to_datetime(date_part)
                    return parsed.strftime("%a, %d %b %Y %H:%M:%S %z")
                except Exception:
                    pass
            return ""
        except Exception:
            return ""

    @staticmethod
    def _safe_get_content(part) -> str:
        """Safely extract content from a message part."""
        try:
            # First, try to get raw bytes and decode with proper charset
            payload = part.get_payload(decode=True)
            if payload and isinstance(payload, bytes):
                decoded = _decode_body(
                    payload, part.get_content_charset(), is_html=part.get_content_type() == "text/html"
                )
                return EmailParser._strip_embedded_mime_headers(decoded)

            # Fallback to get_content() for non-bytes
            payload = part.get_content()
            if isinstance(payload, str):
                return EmailParser._strip_embedded_mime_headers(payload)
        except Exception:
            pass
        return ""

    @staticmethod
    def _strip_embedded_mime_headers(text: str) -> str:
        """Strip MIME headers accidentally embedded in body text.

        Some email senders (e.g. USPS Informed Delivery) include MIME headers
        like 'Content-Type: text/plain; charset=UTF-8' as part of the body
        content. This strips them from the beginning of the text.
        """
        return re.sub(
            r"^(\s*Content-(?:Type|Transfer-Encoding|Disposition)[^\n]*\n)+\s*", "", text, flags=re.IGNORECASE
        )

    @staticmethod
    def _strip_html(html_content: str) -> str:
        """Strip HTML tags and extract text content.

        Uses lxml to properly parse HTML and extract only visible text,
        correctly handling style/script blocks and malformed HTML. Block
        elements separate words; inline elements leave a word whole.
        """
        return EmailParser._extract_html_text(html_content)[0]

    @staticmethod
    def _extract_html_text(html_content: str) -> tuple[str, str, str]:
        """Return the text of HTML, that text with image alt text in place, and the alt text alone."""
        # A space before each opening and closing tag covers both edges. Adding
        # it to the source avoids writing text into the tree, where lxml
        # rejects control characters.
        html_content = BLOCK_TAG_RE.sub(" <", html_content)
        try:
            # Parse HTML with lxml (handles malformed HTML well)
            tree = parse_html(html_content)

            # Extract text content
            text = " ".join(tree.text_content().split())

            # One pass in document order. Joining separate queries with "|"
            # takes quadratic time.
            pieces, alts = [], []
            for node in tree.xpath("descendant-or-self::node()[self::text() or self::img[@alt]]"):
                if isinstance(node, str):
                    pieces.append(node)
                elif alt := node.get("alt").strip():
                    pieces.append(f" {alt} ")
                    alts.append(alt)
            return text, " ".join("".join(pieces).split()), " ".join(" ".join(alts).split())
        except Exception:
            # Fallback to simple regex if lxml fails
            text = STYLE_TAG_RE.sub(" ", html_content)
            text = SCRIPT_TAG_RE.sub(" ", text)
            alts = []

            def show_alt(image):
                alt = image[1] or image[2] or ""
                if not html.unescape(alt).strip():
                    return image[0]
                alts.append(alt)
                return f" {alt} <img "

            with_alts = IMAGE_ALT_RE.sub(show_alt, text)
            return tuple(
                " ".join(html.unescape(HTML_TAG_RE.sub("", source)).split())
                for source in (text, with_alts, " ".join(alts))
            )

    @staticmethod
    def _strip_pasted_html(text: str) -> str:
        """Extract the text of a plain part that its sender filled with HTML.

        Outlook's conditional comments identify such a part. Text after a
        comment that never closes would be lost, so that part stays as it is.
        """
        if CONDITIONAL_COMMENT not in text or text.rfind("<!--") > text.rfind("-->"):
            return text
        # Links and addresses in angle brackets would be removed as tags.
        return EmailParser._strip_html(BRACKETED_LINK_RE.sub(r" \1 ", text))

    @staticmethod
    def parse_file(
        filepath: Path = None, content: bytes = None, *, for_reading: bool = False, read_attachment=None
    ) -> dict:
        """Parse an .eml file and extract searchable content.

        Args:
            filepath: Path to .eml file (reads from disk)
            content: Raw email bytes (avoids disk read if already loaded)
            for_reading: Exclude attachment contents, except for the text of a message
                that is only a readable file, retain filename boundaries,
                and propagate parse failures instead of returning indexing fallbacks.
            read_attachment: For indexing, called with the format, contents, name and
                charset of each supported attachment. The text it returns joins the
                body but not the snippet. See AttachmentReader.for_message.

        Returns:
            Decoded subject, sender, recipients, date_str and body. Indexing returns
            a joined attachments string, thread_inputs and a snippet, and its body
            holds the text of both the plain and the HTML parts, with the alt text
            of images and the text from read_attachment; reading returns an attachment_names list.
        """
        try:
            raw_content = None
            if content is not None:
                raw_content = content
                msg = parse_message(content)
            elif filepath is not None:
                with open(filepath, "rb") as f:
                    raw_content = f.read()
                msg = parse_message(raw_content)
            else:
                raise ValueError("Must provide filepath or content")
        except Exception as e:
            if for_reading:
                raise
            # If even parsing fails, return minimal info
            return {
                "subject": "",
                "sender": "",
                "recipients": "",
                "date_str": "",
                "body": f"[Parse error: {e}]",
                "snippet": f"[Parse error: {e}]",
                "attachments": "",
                "thread_inputs": derive_thread_inputs(Message()),
            }

        # Extract headers safely
        # Try to get charset from Content-Type for fallback decoding
        content_charset = None
        try:
            content_charset = msg.get_content_charset()
        except Exception:
            pass

        subject = EmailParser._safe_get_header(msg, "Subject", content_charset, raw_content)
        sender = EmailParser._safe_get_header(msg, "From", content_charset, raw_content)

        # Combine all recipient fields
        recipients = []
        for header in ["To", "Cc", "Bcc"]:
            val = EmailParser._safe_get_header(msg, header, content_charset, raw_content)
            if val:
                recipients.append(val)
        recipients_str = ", ".join(recipients)

        date_str = EmailParser._safe_get_header(msg, "Date", raw_content=raw_content)

        # If no Date header, try to extract from Received header
        if not date_str:
            date_str = EmailParser._extract_date_from_received(msg)

        # Try to parse and normalize the date to avoid garbled weekday names
        date_str = EmailParser._normalize_date(date_str)

        if for_reading:
            plain, rich, names = [], [], []

            def visit(part):
                if is_attachment(part):
                    filename = extract_attachment_filename(part)
                    if filename:
                        names.append(EmailParser._sanitize_header(filename))
                    return
                # Forwarded message attachments are not the selected body.
                if part.get_content_type() == "message/rfc822":
                    return
                if part.is_multipart():
                    for child in part.iter_parts():
                        visit(child)
                elif part.get_content_type() in ("text/plain", "text/html"):
                    # Preserve valid declared Unicode (including emoji-only
                    # bodies); indexing's readability heuristic is not a decoder.
                    try:
                        if codec_name(part.get_content_charset() or "") != "utf-8":
                            raise LookupError
                        text = part.get_content(errors="strict")
                    except (LookupError, UnicodeError):
                        text = EmailParser._safe_get_content(part)
                    text = EmailParser._strip_embedded_mime_headers(text)
                    if text.strip():
                        if part.get_content_type() == "text/plain":
                            plain.append(text)
                        else:
                            rich.append(EmailParser._strip_html(text))

            lone = read_lone_file(msg)
            if lone is None and (msg.is_multipart() or msg.get_content_type() in ("text/plain", "text/html")):
                visit(msg)
            elif lone is None:
                plain.append(EmailParser._safe_get_content(msg))
            else:
                if lone.filename:
                    names.append(EmailParser._sanitize_header(lone.filename))
                text = EmailParser._strip_embedded_mime_headers(lone.text or "")
                plain.append(EmailParser._strip_html(text) if lone.kind == HTML else text)
            # Mail that quotes such markup as its content shows it in the HTML
            # part's text too, and keeps it.
            if rich and not any(CONDITIONAL_COMMENT in text for text in rich):
                plain = [text for text in map(EmailParser._strip_pasted_html, plain) if text]
            return {
                "subject": subject,
                "sender": sender,
                "recipients": recipients_str,
                "date_str": date_str,
                "body": "\n".join(plain or rich),
                "attachment_names": names,
            }

        # Extract body text
        text_parts = []  # Plain text, or the whole body of a single-part message
        html_parts = []  # Results of _extract_html_text
        preview_parts = []
        attachments = []
        attachment_texts = []

        def read_contents(part, filename, attached):
            """Add the text of a supported attachment. Return False if the part is to be read as message text."""
            content_type = part.get_content_type()
            as_text = content_type == "text/plain" or (content_type == "text/html" and not (attached and preview_parts))
            if read_attachment is None or part.is_multipart() or (as_text and not attached):
                return False
            if content_type.startswith(("image/", "audio/", "video/")):
                return False
            data = part.get_payload(decode=True)
            kind = kind_of(data, content_type, filename)
            if kind is None or (as_text and kind in (TEXT, HTML)):
                return False
            text = read_attachment(kind, data, filename, part.get_content_charset())
            attachment_texts.append(text)
            # A text can start like another format. Only then is there text without zero bytes to read below.
            return bool(text) or not content_type.startswith("text/") or b"\0" in data

        try:
            if msg.is_multipart():
                for part in msg.walk():
                    try:
                        content_type = part.get_content_type()

                        # Get attachment filenames
                        filename = ""
                        attached = is_attachment(part)
                        if attached:
                            try:
                                # Not get_filename(): it returns None for the
                                # malformed parameters this recovers by hand
                                filename = extract_attachment_filename(part)
                                if filename:
                                    attachments.append(EmailParser._sanitize_header(filename))
                            except Exception:
                                pass

                        # Extract text content
                        if read_contents(part, filename, attached):
                            continue
                        if content_type == "text/plain":
                            text = EmailParser._safe_get_content(part)
                            if text:
                                text_parts.append(text)
                                preview_parts.append(text)
                        elif content_type == "text/html":
                            # An attached page stands in only for a missing body
                            if attached and preview_parts:
                                continue
                            extracted = EmailParser._extract_html_text(EmailParser._safe_get_content(part))
                            html_parts.append(extracted)
                            text = extracted[0]
                            if text and not "".join(preview_parts).strip():
                                preview_parts = [text]
                    except Exception:
                        continue
            else:
                lone = read_lone_file(msg)
                if lone is None:
                    text = EmailParser._safe_get_content(msg)
                    is_html = msg.get_content_type() == "text/html"
                else:
                    text = EmailParser._strip_embedded_mime_headers(lone.text or "")
                    is_html = lone.kind == HTML
                    if lone.filename:
                        attachments.append(EmailParser._sanitize_header(lone.filename))
                    if lone.text is None and read_attachment and lone.kind not in (None, TEXT, HTML):
                        attachment_texts.append(
                            read_attachment(lone.kind, lone.data, lone.filename, msg.get_content_charset())
                        )
                if text:
                    indexed_text = text
                    if is_html:
                        text, indexed_text, _ = EmailParser._extract_html_text(text)
                    text_parts.append(indexed_text)
                    preview_parts.append(text)
        except Exception:
            pass

        # Repeating the plain text would grow the index without adding a match
        indexed_words = f" {' '.join(' '.join(text_parts).split())} "
        new_html_parts = [alts if f" {text} " in indexed_words else with_alts for text, with_alts, alts in html_parts]
        preview = "\n".join(preview_parts)

        return {
            "subject": subject,
            "sender": sender,
            "recipients": recipients_str,
            "date_str": date_str,
            "body": "\n".join([*text_parts, *filter(None, new_html_parts), *filter(None, attachment_texts)]),
            "snippet": preview[:200] + "..." if len(preview) > 200 else preview,
            "attachments": ", ".join(attachments),
            "thread_inputs": derive_thread_inputs(msg),
        }


def is_attachment(part) -> bool:
    """Recognize explicit attachments and named inline MIME parts."""
    if part.get_content_disposition() == "attachment":
        return True
    try:
        return bool(part.get_filename())
    except Exception:
        return False


def _is_readable(text: str) -> bool:
    """Whether decoded contents are text, judged by the control characters at both ends.

    Compressed or encrypted data has about one such character in ten. It can
    follow long readable metadata, as in a photo.
    """
    return all(len(BINARY_CHARACTER_RE.findall(end)) <= max(3, 0.03 * len(end)) for end in (text[:4000], text[-4000:]))


def _is_undecoded(msg, data: bytes) -> bool:
    """Whether Python returned base64 or uuencoded contents as they are, because they are damaged."""
    encoding = msg.get("Content-Transfer-Encoding", "")
    encoding = getattr(encoding, "cte", str(encoding)).strip().lower()
    if encoding not in ("base64", "x-uuencode", "uuencode", "uue", "x-uue"):
        return False
    try:
        source = msg.get_payload()[:1000]
    except ValueError:  # Python reads a stray byte with the declared charset, and some charsets fail
        return False
    if WORDS_RE.search(source) and not UUENCODE_BEGIN_RE.search(source):
        return False  # Plain text with a wrong header
    # Python drops the line ends of damaged base64. A stray byte that is not ASCII proves nothing.
    source = b"".join(source.encode("ascii", "ignore").split())
    start = b"".join(data[:4000].decode("ascii", "ignore").encode().split())
    return bool(source) and start.startswith(source)


class LoneFile(NamedTuple):
    """The contents of a message that is one part, other than ordinary text mail."""

    filename: str  # Empty if the part is the message body
    data: bytes
    kind: str | None
    text: str | None  # None if the contents are not readable


def read_lone_file(msg) -> LoneFile | None:
    """Read a message whose whole content is one file, or a body that is not declared as text.

    Return None for ordinary text mail and for multipart mail.
    """
    if msg.is_multipart():
        return None
    main_type, content_type = msg.get_content_maintype(), msg.get_content_type()
    # A multipart message that is not divided into parts is damaged, and its source is shown.
    is_text = main_type in ("text", "multipart", "message")
    filename = extract_attachment_filename(msg)
    # is_attachment() misses malformed names that extract_attachment_filename() recovers
    is_named = is_attachment(msg) or filename != "attachment"
    data = msg.get_payload(decode=True) or b""
    is_zip = data.startswith(b"PK\x03\x04")
    if is_text and not is_named and not is_zip and not data.startswith(b"%PDF-"):
        return None

    is_media = main_type in ("image", "audio", "video")
    kind = None if is_media else kind_of(data, content_type, filename)
    if kind == PDF and not PDF_OBJECT_RE.search(data):
        kind = kind_of(b" ", content_type, filename)  # A text that mentions a PDF header has its declared kind
    text = None
    if kind in (None, TEXT, HTML) and not (is_media or is_zip or _is_undecoded(msg, data)):
        text = _decode_body(data, msg.get_content_charset(), is_html=kind == HTML)
        if not _is_readable(text):
            text = None
    return LoneFile(filename if is_named or text is None else "", data, kind, text)


# Control characters, and those that reorder the text around them. A name with
# U+202E can show an .exe file as .jpg.
FILENAME_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")

# Joins a folded header back onto one line, per RFC 5322 unfolding
HEADER_UNFOLD_RE = re.compile(rb"\r?\n[ \t]+")

# Extracts RFC 2231 encoded filename parts
# Handles both: filename*=charset''value and filename*0*=charset''value
RFC2231_FILENAME_RE = re.compile(rb"filename\*(\d*)\*?=([^;\r\n]+)", re.IGNORECASE)

# Matches a plain filename= parameter, quoted or bare
SIMPLE_FILENAME_RE = re.compile(rb'filename=[ \t]*(?:"([^"]*)"|([^;\r\n]+))', re.IGNORECASE)


def _fix_mojibake_filename(filename: str) -> str:
    """Fix mojibake in attachment filenames.

    Some old emails have raw non-ASCII bytes in filenames without proper
    MIME encoding. Python's email library decodes them as latin-1/ASCII,
    producing mojibake. This function detects and fixes such cases.

    Args:
        filename: Potentially mojibake filename

    Returns:
        Properly decoded filename
    """
    if not filename:
        return filename

    # Check if the filename looks like mojibake (high latin-1 chars that
    # could be EUC-KR/CP949 bytes interpreted as latin-1)
    try:
        # Try to encode as latin-1 to get raw bytes
        raw_bytes = filename.encode("latin-1")
    except UnicodeEncodeError:
        # Contains chars outside latin-1, not simple mojibake
        return filename

    # Check if it has high bytes (potential CJK encoding)
    if not any(b >= 0x80 for b in raw_bytes):
        return filename  # All ASCII, no mojibake

    # Try to decode as various CJK encodings
    for encoding in ["euc-kr", "cp949", "utf-8", "gb2312", "gbk", "shift_jis"]:
        try:
            decoded = raw_bytes.decode(encoding)
            # Validate that result looks like readable text
            # (contains Hangul, CJK, or mostly printable ASCII)
            hangul_cjk = sum(
                1
                for c in decoded
                if "\uac00" <= c <= "\ud7af"  # Hangul
                or "\u4e00" <= c <= "\u9fff"  # CJK
                or "\u3040" <= c <= "\u30ff"
            )  # Japanese
            if hangul_cjk > 0:
                return decoded
        except (UnicodeDecodeError, LookupError):
            continue

    return filename  # Return original if nothing worked


def _raw_content_disposition(part) -> bytes:
    """Return the part's Content-Disposition exactly as it arrived.

    Not as_bytes(): when a parameter is malformed enough that the policy
    rejects it, the generator rebuilds the header from the parsed value and
    the original text is gone — and whether it does that turns on incidental
    details like whether the header was folded. raw_items() hands back the
    unparsed value every time, and never walks the payload.
    """
    values = [str(value) for name, value in part.raw_items() if name.lower() == "content-disposition"]
    # Header values arrive as str with any non-ASCII bytes carried in
    # surrogates; surrogateescape puts the original bytes back.
    raw = "\n".join(values).encode("utf-8", "surrogateescape")
    return HEADER_UNFOLD_RE.sub(b" ", raw)


def extract_attachment_filename(part) -> str:
    """Return the part's decoded attachment filename, or "attachment" if it has none.

    Control characters become spaces: a line break is not valid in the response
    header or the URL that carries the name, and a direction control can
    disguise its extension.
    """
    name = replace_surrogates(_decode_attachment_filename(part))
    return FILENAME_CONTROL_RE.sub(" ", name).strip() or "attachment"


def _decode_attachment_filename(part) -> str:
    """Extract attachment filename with proper charset handling.

    Python's email library can corrupt non-ASCII filenames that aren't
    properly MIME-encoded. This function extracts the raw bytes from
    the part and decodes them properly, handling RFC 2231 encoding.

    Args:
        part: Email MIME part

    Returns:
        Properly decoded filename, or "attachment" if none found
    """
    from urllib.parse import unquote_to_bytes

    try:
        raw_part = _raw_content_disposition(part)

        # FIRST: Check for RFC2231 + MIME hybrid encoding (filename*N="=?UTF-8?B?...?=")
        # Some email clients incorrectly combine RFC2231 continuation with MIME encoded-words
        # This must be checked first because the quoted values break standard RFC2231 parsing
        rfc2231_mime_re = re.compile(rb'filename\*\d+="([^"]+)"', re.IGNORECASE)
        mime_matches = rfc2231_mime_re.findall(raw_part)
        if mime_matches:
            # Join all parts and clean up
            combined_value = b"".join(mime_matches).replace(b"\r\n ", b" ").replace(b"\r\n", b"").replace(b"\n ", b" ")
            combined_str = combined_value.decode("ascii", errors="ignore")

            # Check if it contains MIME encoded-words
            if "=?" in combined_str and "?=" in combined_str:
                # Extract MIME encoded-words
                mime_word_re = re.compile(r"=\?([^?]+)\?([BbQq])\?([^?]+)\?=")
                mime_parts = mime_word_re.findall(combined_str)
                if mime_parts:
                    decoded_parts = []
                    for charset_name, encoding, encoded_text in mime_parts:
                        try:
                            if encoding.upper() == "B":
                                # Base64 - fix padding
                                padding = 4 - (len(encoded_text) % 4) if len(encoded_text) % 4 else 0
                                encoded_text += "=" * padding
                                decoded_bytes = base64.b64decode(encoded_text)
                            else:
                                # Quoted-printable
                                import quopri

                                decoded_bytes = quopri.decodestring(encoded_text.encode("ascii"))

                            # Decode with charset
                            cs = charset_name.lower()
                            decoded = decode_bytes(decoded_bytes, cs, "replace")
                            if decoded is None:
                                decoded = decoded_bytes.decode("utf-8", errors="replace")
                            decoded_parts.append(decoded)
                        except Exception:
                            continue

                    if decoded_parts:
                        result = "".join(decoded_parts)
                        if "\ufffd" not in result:
                            return result

        # SECOND: Look for standard RFC 2231 encoded filename
        # Handles both: filename*=charset''value and filename*0*=charset''value
        filename_parts = []

        for match in RFC2231_FILENAME_RE.finditer(raw_part):
            # Part number may be empty (single part) or a number (multi-part)
            part_num_bytes = match.group(1)
            part_num = int(part_num_bytes) if part_num_bytes else 0
            value = match.group(2).strip()

            # Skip if value starts with quote (handled above as hybrid)
            if value.startswith(b'"'):
                continue

            # First part has charset''value format
            if b"''" in value:
                charset_bytes, encoded_value = value.split(b"''", 1)
                charset = charset_bytes.decode("ascii", errors="ignore").lower()
                # unknown-8bit is often EUC-KR for Korean emails
                if charset in ("unknown-8bit", ""):
                    charset = "euc-kr"
            else:
                # Continuation parts don't have charset prefix
                encoded_value = value
                charset = "euc-kr"

            # URL-decode the value
            try:
                decoded_bytes = unquote_to_bytes(encoded_value.decode("ascii"))
                filename_parts.append((part_num, decoded_bytes, charset))
            except Exception:
                continue

        if filename_parts:
            # Sort by part number and combine
            filename_parts.sort(key=lambda x: x[0])
            combined = b"".join(p[1] for p in filename_parts)
            charset = filename_parts[0][2]  # Use charset from first part

            # Try the specified charset first, then fallbacks
            for enc in [charset, "euc-kr", "cp949", "utf-8", "gb2312", "shift_jis"]:
                decoded = decode_bytes(combined, enc)
                if decoded is None:
                    continue
                # Validate it has readable CJK content
                if any(
                    "\uac00" <= c <= "\ud7af"  # Hangul
                    or "\u4e00" <= c <= "\u9fff"  # CJK
                    or "\u3040" <= c <= "\u30ff"  # Japanese
                    for c in decoded
                ):
                    return decoded
                # If no CJK but decoded without errors, use it
                if enc in ["utf-8", charset]:
                    return decoded

            # idna cannot replace the bytes it rejects, which leaves no name to show
            if codec_name(charset) and decode_bytes(combined, charset, "replace") is None:
                return "attachment"

        # THIRD: Read the plain filename= parameter out of the raw header.
        # Two things land here: raw non-ASCII bytes with no encoding declared
        # at all, and RFC 2047 encoded-words used as the parameter value. The
        # latter is illegal but common in the wild, and an unquoted one is
        # rejected wholesale by the strict policy — get_filename() returns
        # None for it, so this is the only place it can be recovered.
        simple_match = SIMPLE_FILENAME_RE.search(raw_part)
        if simple_match:
            raw_filename = (simple_match.group(1) or simple_match.group(2)).strip()

            if b"=?" in raw_filename and b"?=" in raw_filename:
                decoded = EmailParser._decode_header_value(raw_filename.decode("ascii", errors="replace"))
                if decoded and "\ufffd" not in decoded:
                    return decoded

            # Check if it has high bytes (non-ASCII)
            if any(b >= 0x80 for b in raw_filename):
                # Try various CJK encodings
                for enc in ["euc-kr", "cp949", "utf-8", "gb2312", "gbk", "shift_jis", "cp1251", "koi8-r"]:
                    try:
                        decoded = raw_filename.decode(enc)
                        # Validate - should have CJK/Cyrillic chars
                        if any(
                            "\uac00" <= c <= "\ud7af"  # Hangul
                            or "\u4e00" <= c <= "\u9fff"  # CJK
                            or "\u0400" <= c <= "\u04ff"  # Cyrillic
                            or "\u3040" <= c <= "\u30ff"  # Japanese
                            for c in decoded
                        ):
                            return decoded
                    except (UnicodeDecodeError, LookupError):
                        continue

    except Exception:
        pass

    # Fall back to standard get_filename() with mojibake fix
    filename = part.get_filename()
    if filename:
        # MIME-encoded filenames first: Python doesn't decode RFC 2047
        # encoded-words in parameter values, and an encoded-word says what its
        # charset is — the mojibake fix below only guesses.
        if "=?" in filename:
            decoded = EmailParser._decode_header_value(filename)
            if decoded and "\ufffd" not in decoded:
                return decoded
        # Check for replacement characters (corruption)
        if "\ufffd" not in filename:
            fixed = _fix_mojibake_filename(filename)
            if fixed:
                return fixed
        return filename

    return "attachment"
