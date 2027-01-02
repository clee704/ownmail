"""Web interface for browsing and searching the email archive."""

import email
import html
import mimetypes
import os
import re
import sqlite3
import threading
import time
import webbrowser
from contextlib import suppress
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urlencode, urlsplit
from zoneinfo import ZoneInfo

from flask import Flask, abort, g, make_response, redirect, render_template, request, send_file

from ownmail import roles
from ownmail.archive import EmailArchive
from ownmail.config import resolve_timezone
from ownmail.conversations import Conversation, read_conversation, search_conversations
from ownmail.database import is_database_failure
from ownmail.download_lock import LockHeld
from ownmail.index_memo import IndexMemo
from ownmail.message_content import (
    _attachment_bytes,
    _attachment_parts,
    _decode_text_body,
    _extract_body_content,
    _has_remote_content,
    _hide_blocked_images,
    _inline_cid_images,
    _inline_content_type,
    _message_body,
    decode_header,
    without_direction_controls,
)
from ownmail.parser import (
    EmailParser,
    extract_attachment_filename,
    parse_html,
    parse_message,
    read_lone_file,
)
from ownmail.query import parse_query
from ownmail.search_limit import SEARCH_SECONDS, SearchStopped, search_time_limit
from ownmail.spelling import suggest_query
from ownmail.terminal import printable
from ownmail.web_csrf import referer_allowed, register_csrf_protection, resolve_allowed_origins
from ownmail.web_downloads import (
    DOWNLOAD_INTERVALS,
    register_downloads,
    save_web_config,
    serialize_config_writes,
    web_section,
)
from ownmail.web_hosts import (
    browser_url,
    has_ambiguous_url_characters,
    is_local_path,
    register_cross_site_check,
    register_host_check,
    resolve_allowed_hosts,
)
from ownmail.web_static import register_static_versions

# While remote content is blocked, the page loads only from the archive's host
# and data: URIs, so the browser refuses every remote image, font, stylesheet,
# audio and video, whichever HTML or CSS feature asks for it. data: keeps
# inline cid: images; style-src 'unsafe-inline' keeps the message's styles.
# Loaded messages restrict scripts without limiting other remote content, and so
# does every response without a policy of its own.
MESSAGE_CSP = "script-src 'self'"
IMAGE_BLOCKING_CSP = f"default-src 'self' data:; {MESSAGE_CSP}; style-src 'self' 'unsafe-inline'"

# Denies everything and drops the response into an opaque origin, so an inline
# attachment cannot reach the archive around it.
ATTACHMENT_CSP = "default-src 'none'; sandbox"

# Every response refuses to be framed by another site
FRAME_CSP = "frame-ancestors 'self'"

# Real Authentication-Results headers are far shorter. Reading megabytes of one
# would hold up the page.
MAX_AUTHENTICATION_RESULTS_LENGTH = 100_000

# The From domain in a DMARC result. Some servers write the whole address.
HEADER_FROM_RE = re.compile(r"header\.from=<?(?:[^<>@,]+@)?([^<>@,]+)>?")


def _without_quotes_and_comments(header: str) -> str:
    """Empty the quoted strings and drop the comments of a structured header.

    Return an empty string when one of them never ends, or when a comment holds
    a quote, even an escaped one. Some servers copy a quoted address into a
    comment as it is, and text inside the quotes could then end the comment.
    """
    kept = []
    comments = 0
    quoted = escaped = False
    for char in header:
        if char == '"' and comments:
            return ""
        if escaped:
            escaped = False
        elif char == "\\" and (quoted or comments):
            escaped = True
        elif char == '"':
            quoted = not quoted
            kept.append(char)
        elif quoted:
            continue
        elif char == "(":
            comments += 1
            kept.append(" ")
        elif char == ")" and comments:
            comments -= 1
        elif not comments:
            kept.append(char)
    return "" if quoted or comments else "".join(kept)


def _passed_dmarc(msg: email.message.Message, address: str) -> bool:
    """Whether the receiving server confirmed the domain of the From address.

    Each server adds its header above the ones that arrived, so only the first
    is the receiving server's own. The sender could have written the others,
    and can put text in the quoted strings and comments of the first.
    """
    # The value as it arrived: Python would decode an encoded word that the
    # sender hid in an address into further results.
    header = next((str(value) for name, value in msg.raw_items() if name.lower() == "authentication-results"), "")
    if len(header) > MAX_AUTHENTICATION_RESULTS_LENGTH:
        return False
    plain = " ".join(_without_quotes_and_comments(header).lower().split())
    parts = [part.split() for part in plain.replace(" =", "=").replace("= ", "=").split(";")]
    results = [words for words in parts if words and words[0].startswith("dmarc=")]
    if len(results) != 1 or results[0][0] != "dmarc=pass":
        return False
    domains = [HEADER_FROM_RE.fullmatch(word) for word in results[0] if word.startswith("header.from=")]
    if len(domains) != 1 or not domains[0]:
        return False
    # A server may name the organization's domain for an address below it.
    return f".{address.rpartition('@')[2].lower()}".endswith(f".{domains[0][1]}")


def _protect_response(response):
    """Restrict what a browser keeps, runs and reveals of a response, whichever view or check made it."""
    if request.endpoint not in ("static", "favicon"):
        # Mail must not stay in a cache, and no link's host may be looked up before a click.
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-DNS-Prefetch-Control"] = "off"
    policy = response.headers.get("Content-Security-Policy", MESSAGE_CSP)
    # A framed search page would reveal whether a guessed query has results.
    if "frame-ancestors" not in policy:
        response.headers["Content-Security-Policy"] = f"{policy}; {FRAME_CSP}"
    # Remote images and links would otherwise send the archive's host name.
    response.headers.setdefault("Referrer-Policy", "same-origin")
    # A browser must not find a page or script in a message or attachment.
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _get_server_timezone_name() -> str:
    """Return the server's local timezone name (e.g. 'Asia/Seoul')."""
    try:
        # Try to get IANA name from /etc/localtime symlink (macOS / Linux)
        import subprocess

        result = subprocess.run(
            ["readlink", "/etc/localtime"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if result.returncode == 0 and "zoneinfo/" in result.stdout:
            return result.stdout.strip().split("zoneinfo/")[-1]
    except Exception:
        pass
    # Fallback: use TZ env var or UTC offset
    tz_env = os.environ.get("TZ")
    if tz_env:
        return tz_env
    offset = datetime.now().astimezone().strftime("%z")
    return f"UTC{offset[:3]}:{offset[3:]}"


# Common IANA timezones grouped by region for the settings dropdown
# Flat timezone list sorted by UTC offset, following industry standard.
# Covers all major offsets from UTC-12 to UTC+14 with representative cities.
COMMON_TIMEZONES = [
    "Pacific/Pago_Pago",  # UTC-11:00  Pago Pago
    "Pacific/Honolulu",  # UTC-10:00  Honolulu
    "America/Anchorage",  # UTC-09:00  Anchorage
    "America/Los_Angeles",  # UTC-08:00  Los Angeles
    "America/Vancouver",  # UTC-08:00  Vancouver
    "America/Denver",  # UTC-07:00  Denver
    "America/Phoenix",  # UTC-07:00  Phoenix (no DST)
    "America/Chicago",  # UTC-06:00  Chicago
    "America/Mexico_City",  # UTC-06:00  Mexico City
    "America/New_York",  # UTC-05:00  New York
    "America/Toronto",  # UTC-05:00  Toronto
    "America/Bogota",  # UTC-05:00  Bogota
    "America/Lima",  # UTC-05:00  Lima
    "America/Caracas",  # UTC-04:00  Caracas
    "America/Santiago",  # UTC-04:00  Santiago
    "America/Halifax",  # UTC-04:00  Halifax
    "America/St_Johns",  # UTC-03:30  St. John's
    "America/Sao_Paulo",  # UTC-03:00  São Paulo
    "America/Argentina/Buenos_Aires",  # UTC-03:00  Buenos Aires
    "Atlantic/South_Georgia",  # UTC-02:00  South Georgia
    "Atlantic/Azores",  # UTC-01:00  Azores
    "Atlantic/Cape_Verde",  # UTC-01:00  Cape Verde
    "UTC",  # UTC+00:00
    "Europe/London",  # UTC+00:00  London
    "Africa/Lagos",  # UTC+01:00  Lagos
    "Europe/Paris",  # UTC+01:00  Paris
    "Europe/Berlin",  # UTC+01:00  Berlin
    "Europe/Amsterdam",  # UTC+01:00  Amsterdam
    "Europe/Rome",  # UTC+01:00  Rome
    "Europe/Madrid",  # UTC+01:00  Madrid
    "Europe/Zurich",  # UTC+01:00  Zurich
    "Europe/Stockholm",  # UTC+01:00  Stockholm
    "Africa/Cairo",  # UTC+02:00  Cairo
    "Africa/Johannesburg",  # UTC+02:00  Johannesburg
    "Europe/Athens",  # UTC+02:00  Athens
    "Europe/Bucharest",  # UTC+02:00  Bucharest
    "Europe/Helsinki",  # UTC+02:00  Helsinki
    "Europe/Kyiv",  # UTC+02:00  Kyiv
    "Asia/Jerusalem",  # UTC+02:00  Jerusalem
    "Europe/Istanbul",  # UTC+03:00  Istanbul
    "Europe/Moscow",  # UTC+03:00  Moscow
    "Asia/Riyadh",  # UTC+03:00  Riyadh
    "Africa/Nairobi",  # UTC+03:00  Nairobi
    "Asia/Baghdad",  # UTC+03:00  Baghdad
    "Asia/Tehran",  # UTC+03:30  Tehran
    "Asia/Dubai",  # UTC+04:00  Dubai
    "Asia/Baku",  # UTC+04:00  Baku
    "Asia/Kabul",  # UTC+04:30  Kabul
    "Asia/Karachi",  # UTC+05:00  Karachi
    "Asia/Tashkent",  # UTC+05:00  Tashkent
    "Asia/Kolkata",  # UTC+05:30  Kolkata
    "Asia/Kathmandu",  # UTC+05:45  Kathmandu
    "Asia/Dhaka",  # UTC+06:00  Dhaka
    "Asia/Yangon",  # UTC+06:30  Yangon
    "Asia/Bangkok",  # UTC+07:00  Bangkok
    "Asia/Jakarta",  # UTC+07:00  Jakarta
    "Asia/Ho_Chi_Minh",  # UTC+07:00  Ho Chi Minh City
    "Asia/Shanghai",  # UTC+08:00  Shanghai
    "Asia/Hong_Kong",  # UTC+08:00  Hong Kong
    "Asia/Taipei",  # UTC+08:00  Taipei
    "Asia/Singapore",  # UTC+08:00  Singapore
    "Asia/Kuala_Lumpur",  # UTC+08:00  Kuala Lumpur
    "Asia/Manila",  # UTC+08:00  Manila
    "Australia/Perth",  # UTC+08:00  Perth
    "Asia/Seoul",  # UTC+09:00  Seoul
    "Asia/Tokyo",  # UTC+09:00  Tokyo
    "Australia/Adelaide",  # UTC+09:30  Adelaide
    "Australia/Sydney",  # UTC+10:00  Sydney
    "Australia/Melbourne",  # UTC+10:00  Melbourne
    "Australia/Brisbane",  # UTC+10:00  Brisbane (no DST)
    "Pacific/Guam",  # UTC+10:00  Guam
    "Pacific/Noumea",  # UTC+11:00  Noumea
    "Pacific/Auckland",  # UTC+12:00  Auckland
    "Pacific/Fiji",  # UTC+12:00  Fiji
    "Pacific/Tongatapu",  # UTC+13:00  Nuku'alofa
    "Pacific/Kiritimati",  # UTC+14:00  Kiritimati
]


def _get_timezone_offset(tz_name: str) -> str:
    """Return the current UTC offset string for a timezone (e.g. '-05:00').

    Returns empty string if the timezone cannot be resolved.
    """
    try:
        tz = ZoneInfo(tz_name)
        now = datetime.now(tz)
        offset = now.strftime("%z")  # e.g. "-0500"
        return f"{offset[:3]}:{offset[3:]}"  # e.g. "-05:00"
    except Exception:
        return ""


def _get_timezone_list_with_offsets() -> list:
    """Return COMMON_TIMEZONES as a flat list with UTC offset labels.

    Each zone becomes a dict with 'value' (IANA name) and 'label' (display text).
    Format: (UTC-05:00) America/New_York
    """
    items = []
    for tz_name in COMMON_TIMEZONES:
        offset = _get_timezone_offset(tz_name)
        label = f"(UTC{offset}) {tz_name}" if offset else tz_name
        items.append({"value": tz_name, "label": label})
    return items


def _to_local_datetime(date_str: str, tz: ZoneInfo | None = None) -> datetime | None:
    """Parse an RFC 2822 date string and convert to the given timezone.

    Args:
        date_str: RFC 2822 date string
        tz: Target timezone (None = server's local timezone)

    Returns None if the date string cannot be parsed.
    """
    if not date_str:
        return None
    try:
        parsed = parsedate_to_datetime(date_str)
        if tz:
            return parsed.astimezone(tz)
        return parsed.astimezone()  # Convert to system local timezone
    except Exception:
        return None


# Default date formats
SEARCH_DATE_FORMAT = "%b %d, %Y"  # e.g. "Jan 27, 2026"
DETAIL_DATE_FORMAT = "%a, %d %b %Y %H:%M:%S"  # e.g. "Tue, 27 Jan 2026 07:16:05"


def _format_date_short(dt: datetime, date_fmt: str | None = None) -> str:
    """Format a datetime as a short date string for search results.

    Uses the configured format if set, otherwise defaults to 'Jan 27, 2026'.
    """
    return dt.strftime(date_fmt or SEARCH_DATE_FORMAT)


def _short_date(date_str: str | None, tz: ZoneInfo | None = None, date_fmt: str | None = None) -> str:
    """Format a Date header for a list, or show its first word if it cannot be read."""
    local_dt = _to_local_datetime(date_str, tz)
    if local_dt:
        return _format_date_short(local_dt, date_fmt)
    return next(iter((date_str or "").split()), "No date")


def _format_date_long(dt: datetime, date_fmt: str | None = None) -> str:
    """Format a datetime as a full date string for email detail view.

    Uses the configured format if set, otherwise defaults to
    'Tue, 27 Jan 2026 07:16:05' (no timezone).
    """
    return dt.strftime(date_fmt or DETAIL_DATE_FORMAT)


def _extract_snippet(msg: email.message.Message, max_len: int = 150) -> str:
    """Extract a text snippet from email body for preview."""
    try:
        # Try to get plain text part first
        if msg.is_multipart():
            for part in msg.walk():
                if part.get_content_type() == "text/plain":
                    payload = part.get_payload(decode=True)
                    if payload:
                        text = _decode_text_body(payload, part.get_content_charset())
                        # Clean up whitespace and invisible Unicode characters
                        text = _clean_snippet_text(text)
                        return text[:max_len] + "..." if len(text) > max_len else text
        else:
            if msg.get_content_type() == "text/plain":
                payload = msg.get_payload(decode=True)
                if payload:
                    text = _decode_text_body(payload, msg.get_content_charset())
                    text = _clean_snippet_text(text)
                    return text[:max_len] + "..." if len(text) > max_len else text
    except Exception:
        pass
    return ""


def _clean_snippet_text(text: str) -> str:
    """Clean up text for snippet display.

    Removes invisible Unicode characters often used by email marketers
    as preheader padding (ZWNJ, ZWJ, ZWSP, etc.), CSS code that leaked
    through, MIME headers embedded in body text, and repetitive padding
    characters.

    Uses lxml for HTML stripping (handles malformed/truncated tags properly).
    """
    if not text:
        return text

    # Strip leading MIME headers embedded in body text
    # Some senders (e.g. USPS) accidentally include MIME headers in the body
    text = re.sub(r"^(\s*Content-(?:Type|Transfer-Encoding|Disposition)[^\n]*\n)+\s*", "", text, flags=re.IGNORECASE)

    # Strip HTML tags using lxml (handles malformed/truncated tags properly)
    if "<" in text:
        try:
            # Plain text can mention a <title> tag
            text = parse_html(text, hide_titles=False).text_content()
        except Exception:
            # Fallback: simple regex if lxml fails
            text = re.sub(r"<style[^>]*>.*?</style>", " ", text, flags=re.DOTALL | re.IGNORECASE)
            text = re.sub(r"<script[^>]*>.*?</script>", " ", text, flags=re.DOTALL | re.IGNORECASE)
            text = re.sub(r"<[^>]+>", " ", text)
            text = re.sub(r"<[^>]*$", "", text)
            text = html.unescape(text)
    else:
        # lxml decodes entities above; tag-free snippets need the same step.
        text = html.unescape(text)

    # Remove zero-width and invisible characters
    # U+200B Zero Width Space
    # U+200C Zero Width Non-Joiner (ZWNJ) - common in marketing emails
    # U+200D Zero Width Joiner (ZWJ)
    # U+FEFF Byte Order Mark / Zero Width No-Break Space
    # U+00AD Soft Hyphen
    # U+2060 Word Joiner
    invisible_chars = "\u200b\u200c\u200d\ufeff\u00ad\u2060"
    for char in invisible_chars:
        text = text.replace(char, "")

    # Remove CSS-like content (selectors with braces)
    # Matches ".class { ... }", "#id { ... }", and element selectors like
    # "body { ... }", "table, td, tr { ... }", "* { ... }", "@media (...) { ... }"
    text = re.sub(r"[.#][\w-]+\s*\{[^}]*\}", "", text)
    text = re.sub(
        r"(?:^|\s)(?:[a-z][a-z0-9-]*(?:\s*,\s*[a-z][a-z0-9-]*)*|\*)\s*\{[^}]*\}", "", text, flags=re.IGNORECASE
    )
    text = re.sub(r"@media\s*[^{]*\{[^}]*(?:\{[^}]*\}[^}]*)*\}", "", text)
    # Remove CSS selectors with attribute selectors like a[x-apple-data-detectors=true]
    text = re.sub(r"\w+\[[^\]]+\]\s*\{[^}]*\}", "", text)

    # Remove repetitive padding patterns (single char repeated with spaces)
    # Matches "ä ä ä ä" or ". . . ." etc.
    text = re.sub(r"(\S)\s+(?:\1\s+){3,}", "", text)

    # Collapse whitespace
    text = " ".join(text.split())
    return text


# Regex patterns for linkifying plain text
URL_RE = re.compile(r'(https?://[^\s<>"\')\]]+)', re.IGNORECASE)
# Matching only from the start of a word keeps a long word from being scanned
# again from each of its characters.
EMAIL_RE = re.compile(r"((?<![a-zA-Z0-9._%+-])[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})")
# Header patterns for embedded messages
HEADER_RE = re.compile(r"^(From|Subject|Date|To|Reply-To|Cc|Bcc):\s*", re.IGNORECASE)
# Quote level pattern (lines starting with >)
QUOTE_RE = re.compile(r"^(&gt;)+")
QUOTE_COLORS = ("#58a6c9", "#7ee787", "#f0a855", "#d2a8ff")

# Levels of quoting shown. Deeper quotes join the last one.
MAX_QUOTE_DEPTH = 20

# Characters of styled HTML after which the rest of a plain text is only
# escaped. A few bytes of text can open and close every quote level.
MAX_STYLED_LENGTH = 2_000_000


def _linkify_line(line: str) -> str:
    """Linkify a single line of text (already HTML-escaped)."""

    def replace_email(match):
        email_addr = match.group(1)
        return f'<a href="mailto:{email_addr}" rel="noopener noreferrer">{email_addr}</a>'

    # URL_RE's captured matches alternate with original text outside the URLs.
    return "".join(
        f'<a href="{part}" target="_blank" rel="noopener noreferrer">{part}</a>'
        if index % 2
        else EMAIL_RE.sub(replace_email, part)
        for index, part in enumerate(URL_RE.split(line))
    )


def _style_line(line: str, open_quotes: int) -> tuple[str, int]:
    """Style one line of plain text that follows open_quotes levels of quoting.

    Returns:
        The line's HTML, and the levels of quoting it leaves open
    """
    escaped = html.escape(line)
    quote_match = QUOTE_RE.match(escaped)
    depth = min(quote_match.group(0).count("&gt;"), MAX_QUOTE_DEPTH) if quote_match else 0

    # Adjust nesting level
    result = ["</div>"] * (open_quotes - depth)
    for level in range(open_quotes, depth):
        color = QUOTE_COLORS[level % len(QUOTE_COLORS)]
        result.append(
            f'<div class="ownmail-quote-level" style="border-left: 2px solid {color}; '
            f'color: {color}; padding-left: 6px; margin-left: 0;">'
        )

    if quote_match:
        rest = _linkify_line(escaped[quote_match.end() :])
        result.append(f'<div class="ownmail-quote-content">{rest or "&nbsp;"}</div>')
    elif header_match := HEADER_RE.match(escaped):
        # Header lines (From:, Subject:, etc.)
        rest = _linkify_line(escaped[header_match.end() :])
        result.append(f'<div><span class="ownmail-email-header-label">{header_match.group(1)}:</span> {rest}</div>')
    else:
        # Regular line - wrap in div
        result.append(f"<div>{_linkify_line(escaped) or '&nbsp;'}</div>")
    return "".join(result), depth


def _linkify(text: str) -> str:
    """Convert URLs, emails, headers, and quotes in plain text to styled HTML.

    Args:
        text: Plain text content

    Returns:
        HTML with URLs/emails as links, headers styled, quotes colored. Text
        beyond MAX_STYLED_LENGTH of it is only escaped.
    """
    lines = text.split("\n")
    result = []
    length = 0
    open_quotes = 0
    for index, line in enumerate(lines):
        if length + len(line) <= MAX_STYLED_LENGTH:
            styled, depth = _style_line(line, open_quotes)
            length += len(styled)
            if length <= MAX_STYLED_LENGTH:
                result.append(styled)
                open_quotes = depth
                continue
        rest = html.escape("\n".join(lines[index:]))
        return "".join(result) + "</div>" * open_quotes + f"<div>{rest}</div>"
    return "".join(result) + "</div>" * open_quotes


def _unquote_display_name(name: str) -> str:
    """Remove header quoting while preserving quotes inside a display name."""
    name = (name or "").strip()
    if name.startswith('"') and name.endswith('"'):
        return name[1:-1].replace('\\"', '"').strip()
    return name


def parse_email_address(addr: str) -> tuple:
    """Parse email address into (name, email) tuple.

    Args:
        addr: Email address string like "John Doe <john@example.com>" or "john@example.com"
              Handles quoted names with special chars: "상점<발신전용>" <sender@example.com>

    Returns:
        Tuple of (name, email) where name may be empty
    """
    if not addr:
        return ("", "")

    addr = addr.strip()

    # Find the last <...> which should contain the email address
    last_open = addr.rfind("<")
    if last_open != -1 and addr.endswith(">"):
        email_addr = addr[last_open + 1 : -1].strip()
        name = addr[:last_open].strip()
        # Strip surrounding quotes from name and unescape internal quotes
        return (_unquote_display_name(name), email_addr)

    # Try to match just email
    match = re.match(r"^<?([^@\s]+@[^>\s]+)>?$", addr)
    if match:
        return ("", match.group(1))

    return ("", "")


def sender_search_url(name: str, address: str) -> str:
    """Find a sender by exact email address, falling back to their name."""
    name = _unquote_display_name(name)
    address = (address or "").strip()
    value = address.lower() if re.fullmatch(r"[^@\s<>]+@[^@\s<>]+", address) else name
    if not value:
        return ""
    query = 'from:"' + value.replace('"', '""') + '"'
    return "/search?" + urlencode({"q": query, "sort": "date_desc"})


def _participants(conversation: Conversation) -> str:
    """Name each sender once, in the order they first wrote."""
    names = {}
    for message in conversation.messages:
        sender = message.sender or ""
        name, address = parse_email_address(decode_header(sender) if "=?" in sender else sender)
        names.setdefault((address or name or sender).lower(), name or address or sender or "(Unknown)")
    return ", ".join(names.values())


def parse_recipients(recipients_str: str) -> list:
    """Parse recipients string into list of parsed addresses.

    Args:
        recipients_str: Comma-separated recipients

    Returns:
        List of dicts with 'name', 'email', 'raw' keys
    """
    if not recipients_str:
        return []

    # Split on commas outside quotes: those with an even number of quotes after them
    parts = []
    start = 0
    quotes_left = recipients_str.count('"')
    for match in re.finditer(r'"|,\s*', recipients_str):
        if match[0] == '"':
            quotes_left -= 1
        elif quotes_left % 2 == 0:
            parts.append(recipients_str[start : match.start()])
            start = match.end()
    parts.append(recipients_str[start:])

    result = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        name, email_addr = parse_email_address(part)
        result.append(
            {
                "name": name,
                "email": email_addr,
                "raw": part,
            }
        )
    return result


# One display name per canonical role, so a system label reads the same
# wherever it came from. TRASH says "(server)" because ownmail already has a
# Trash — the local bin at /trash, where web-UI deletions go. The two are
# unrelated. See doc-9.
_ROLE_NAMES = {
    roles.INBOX: "Inbox",
    roles.SENT: "Sent",
    roles.DRAFTS: "Drafts",
    roles.ALL: "All Mail",
    roles.SPAM: "Spam",
    roles.TRASH: "Trash (server)",
}

# Roles the sidebar offers, in reading order, with their icons.
#
# roles.ALL is deliberately absent. '[Gmail]/All Mail' sits on nearly every
# message of a Gmail-over-IMAP archive, so the entry would duplicate the
# "All Mail" nav item above it with a near-identical count. The raw label stays
# searchable, and a message that carries it still says so in the detail view.
#
# SPAM and TRASH are absent because ownmail does not download them: only mail
# saved by older versions carries those labels, and a second Trash looks like a
# place that is still in use. role: finds that mail and verify reports it.
_ROLE_NAV = (
    (roles.INBOX, "inbox"),
    (roles.SENT, "sent"),
    (roles.DRAFTS, "draft"),
)


def _label_search_url(query: str) -> str:
    """The search a label or role entry points at."""
    return "/search?" + urlencode({"q": query, "sort": "date_desc"})


def _compact_count(count: int) -> str:
    """Shorten a count to fit the sidebar badge: 43127 -> '43.1k'."""
    if count < 1000:
        return str(count)
    return f"{count / 1000:.1f}".removesuffix(".0") + "k"


def _label_nav_entry(name: str, icon: str, query: str, count: int, active_query: str) -> dict:
    """One sidebar row, with the search that produces it."""
    return {
        "name": name,
        "icon": icon,
        "count": count,
        "count_label": _compact_count(count),
        "url": _label_search_url(query),
        "active": query == active_query,
    }


def _label_chips(labels: list, gmail: bool) -> list:
    """An email's labels, named canonically, for the detail view.

    A system label shows its role name and links to role:, so clicking a chip
    and clicking the sidebar entry of the same name land in the same place. The
    raw provider strings stay in the tooltip — they're what the archive holds,
    and what label: searches.

    Two labels that share a role collapse into one chip, since they say the
    same thing about the message.

    ``gmail`` says whether the message came from a Gmail account, whose user
    labels never name a role however they are spelled — see TASK-26.
    """
    chips = {}
    for label in labels:
        # Client state ownmail doesn't archive, and a deliberate parse error to
        # search for. Only present in archives synced before TASK-5.3.
        if label in roles.EPHEMERAL_LABELS:
            continue
        # Where the message was at capture, never refreshed since. The role it
        # would name resolves to nothing now, so a chip would link to an empty
        # search — see roles.STALE_STATE_LABELS.
        if label in roles.STALE_STATE_LABELS:
            continue
        role = roles.role_for_label(label, gmail=gmail)
        name, query = (_ROLE_NAMES[role], f"role:{role}") if role else (label, f'label:"{label}"')
        chip = chips.setdefault(name, {"name": name, "url": _label_search_url(query), "raw": []})
        chip["raw"].append(label)
    return list(chips.values())


def _build_label_nav(label_counts: dict, role_counts: dict, system_labels: set, active_query: str = "") -> dict:
    """Group the archive's labels into sidebar sections.

    System labels collapse into one entry per canonical role, so an archive
    holding both 'SENT' and '[Gmail]/Sent Mail' shows a single "Sent" that
    finds both — which is what role: exists for. Everything else is a user
    label, searched by its raw name.

    Roles with no searchable email are omitted rather than shown as zero.

    Args:
        label_counts: Per-raw-label counts from get_label_counts()
        role_counts: Per-role counts from get_role_counts()
        system_labels: Labels that have a role, from get_system_labels()
        active_query: The current search, for highlighting the matching row

    Returns:
        Dict with 'system' and 'user' entry lists
    """
    system = [
        _label_nav_entry(_ROLE_NAMES[role], icon, f"role:{role}", role_counts[role], active_query)
        for role, icon in _ROLE_NAV
        if role_counts.get(role)
    ]

    user = []
    for label, count in label_counts.items():
        # Ephemeral labels are client state ownmail doesn't archive, and
        # searching one is a deliberate parse error — don't offer it as a
        # destination. Stale state labels are a capture-time snapshot nothing
        # refreshes, so their count would answer a question nobody asked.
        # Labels with a role are covered above or left out on purpose.
        if label in roles.EPHEMERAL_LABELS or label in roles.STALE_STATE_LABELS or label in system_labels:
            continue
        user.append(_label_nav_entry(label, "label", f'label:"{label}"', count, active_query))
    user.sort(key=lambda entry: entry["name"].lower())

    return {"system": system, "user": user}


def create_app(
    archive: EmailArchive,
    verbose: bool = False,
    block_images: bool = False,
    page_size: int = 20,
    trusted_senders: list = None,
    config_path: str = None,
    date_format: str = None,
    auto_scale: bool = True,
    brand_name: str = "ownmail",
    sanitizer=None,
    display_timezone: str = None,
    detail_date_format: str = None,
    allowed_hosts: list = None,
    allowed_origins: list = None,
    conversations: bool = True,
    sign_in=None,
) -> Flask:
    """Create the Flask application.

    Args:
        archive: EmailArchive instance
        verbose: Enable request timing logs
        block_images: Block remote content by default
        page_size: Number of results per page
        trusted_senders: Email addresses whose remote content loads after a DMARC pass
        config_path: Path to config.yaml for updating trusted senders
        date_format: strftime format for search result dates (default: "%b %d, %Y")
        auto_scale: Scale down wide emails to fit viewport
        brand_name: Custom branding name shown in header
        sanitizer: Started HTML sanitizer; required, and must be available
        display_timezone: IANA timezone name (default: server local)
        detail_date_format: strftime format for message view dates (default: "%a, %d %b %Y %H:%M:%S")
        allowed_hosts: Host header values to accept (default: loopback names)
        allowed_origins: Origins accepted for state-changing requests
            (default: the request scheme with each allowed host)
        conversations: List one row per conversation instead of one per message
        sign_in: SignIn that every request must pass; its address replaces
            allowed_hosts and allowed_origins (default: no sign-in)

    Returns:
        Flask application

    Raises:
        ValueError: No sanitizer was given, or it is not available.
    """
    # Message pages embed sender HTML, so no construction path may serve it unsanitized.
    if sanitizer is None or not sanitizer.available:
        raise ValueError("create_app requires a started, available HTML sanitizer")

    # Set templates and static directories relative to this module
    template_dir = os.path.join(os.path.dirname(__file__), "templates")
    static_dir = os.path.join(os.path.dirname(__file__), "static")
    # Python takes the types of these files from the registry on Windows, and
    # with nosniff a browser refuses a script or stylesheet of another type.
    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("text/css", ".css")
    app = Flask(__name__, template_folder=template_dir, static_folder=static_dir)
    app.add_template_filter(without_direction_controls)
    app.config["archive"] = archive
    app.config["verbose"] = verbose
    app.config["block_images"] = block_images
    app.config["page_size"] = page_size
    app.config["trusted_senders"] = {s.lower() for s in (trusted_senders or [])}
    app.config["config_path"] = config_path
    app.config["date_format"] = date_format  # None = default
    app.config["detail_date_format"] = detail_date_format  # None = default
    app.config["timezone"] = resolve_timezone(display_timezone)
    app.config["timezone_name"] = display_timezone or ""
    app.config["auto_scale"] = auto_scale
    app.config["conversations"] = conversations
    app.config["brand_name"] = brand_name
    app.config["sanitizer"] = sanitizer
    app.config["trash_expiry_days"] = 30
    if sign_in:
        allowed_hosts, allowed_origins = [sign_in.host], [sign_in.origin]
    app.config["sign_in_host"] = sign_in and sign_in.host
    app.config["allowed_hosts"] = resolve_allowed_hosts(allowed_hosts)
    app.config["allowed_origins"] = resolve_allowed_origins(allowed_origins)
    # Flask runs these in reverse order, so the first sees the final headers.
    app.after_request(_protect_response)
    register_static_versions(app)
    register_host_check(app)
    if sign_in:
        sign_in.register_gate(app)
    else:
        register_cross_site_check(app)
    csrf_token = register_csrf_protection(app)
    if sign_in:
        sign_in.register_pages(app, csrf_token)
    downloads = register_downloads(app, archive, config_path)

    # Auto-expire old trash on startup
    try:
        expired = archive.auto_expire_trash(days=30)
        if expired > 0:
            print(f"🗑️ Auto-expired {expired} email(s) from trash", flush=True)
    except Exception as error:  # Don't prevent startup
        print(f"⚠️ Could not finish deleting expired mail from trash: {printable(error)}", flush=True)

    index_memo = IndexMemo(archive.db.db_path)

    @app.context_processor
    def inject_brand():
        return {
            "brand_name": app.config["brand_name"],
            "active_count": len({info["cache_id"] for info in get_active_infos().values()}),
            "trash_count": index_memo.get("trash_count", archive.db.get_trash_count),
            "label_nav": get_label_nav(),
        }

    def get_total_emails():
        """Count all mail. Only the list of single messages shows this, so it asks for it itself."""
        if hasattr(type(archive), "consolidated_count"):
            return archive.consolidated_count()
        return archive.db.get_email_count()

    def get_active_infos():
        """Read the Active status of every cached message once per request."""
        if not hasattr(g, "active_infos"):
            g.active_infos = archive.active_infos(index_memo) if hasattr(type(archive), "active_infos") else {}
        return g.active_infos

    def get_active_info(email_id):
        info = get_active_infos().get(email_id)
        if info is None:
            return None
        info = dict(info)
        for field in ("checked_at", "content_at"):
            value = info.get(field)
            try:
                local_dt = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(app.config.get("timezone"))
            except (AttributeError, ValueError):
                local_dt = None
            info[field + "_display"] = local_dt.strftime("%b %d, %Y %H:%M %Z") if local_dt else "unknown"
        info["cached_view"] = info["cache_id"] == email_id
        # Scheduled mail and mail in an unknown state can be Active outside both folders.
        info["folders"] = [_ROLE_NAMES[role] for role in (roles.INBOX, roles.DRAFTS) if role in info["roles"]]
        info["folders"] = info["folders"] or ["Active"]
        return info

    def readable_email(email_id):
        if hasattr(type(archive), "get_readable_email"):
            row = archive.get_readable_email(email_id)
        else:
            row = archive.db.get_email_by_id(email_id)
        if not row:
            abort(404)
        filepath = (archive.archive_dir / row[1]).resolve()
        if not filepath.is_relative_to(archive.archive_dir.resolve()):
            active = get_active_info(email_id)
            if not active or not active["cached_view"]:
                abort(404)
        if not filepath.is_file():
            abort(404)
        return row, filepath

    def get_label_nav():
        """Build the sidebar's label sections for the current request.

        The counts are read again after each change to the index, so a sync or
        a trash action is visible immediately. A locked or unreadable database
        degrades to an empty sidebar — the labels are navigation, and losing
        them shouldn't take the page down with them.
        """
        try:
            return _build_label_nav(
                index_memo.get("label_counts", archive.db.get_label_counts),
                index_memo.get("role_counts", archive.db.get_role_counts),
                index_memo.get("system_labels", archive.db.get_system_labels),
                request.args.get("q", "").strip(),
            )
        except sqlite3.Error as e:
            if verbose:
                print(f"[verbose] Label sidebar unavailable: {e}", flush=True)
            return {"system": [], "user": []}

    if verbose:

        @app.before_request
        def before_request():
            g.start_time = time.time()

        @app.after_request
        def after_request(response):
            if hasattr(g, "start_time"):
                elapsed = time.time() - g.start_time
                print(f"[{request.method}] {request.path} - {elapsed:.2f}s", flush=True)
            return response

    @app.route("/")
    def index():
        # Redirect to search page which now shows newest emails by default
        return redirect("/search")

    @app.route("/favicon.ico")
    def favicon():
        return send_file(os.path.join(static_dir, "favicon.ico"), mimetype="image/vnd.microsoft.icon")

    @app.route("/manifest.webmanifest")
    def web_manifest():
        return {
            "id": "/",
            "name": app.config["brand_name"],
            "start_url": "/search",
            "scope": "/",
            "display": "standalone",
            "theme_color": "#ffffff",
            "background_color": "#ffffff",
            "icons": [
                {"src": "/static/icon-192.png?v=2", "sizes": "192x192", "type": "image/png"},
                {"src": "/static/icon-512.png?v=2", "sizes": "512x512", "type": "image/png"},
            ],
        }, {"Content-Type": "application/manifest+json"}

    def get_back_to_search_url() -> str | None:
        """Recover a local results URL from the link or the previous page."""
        explicit = "return_to" in request.args
        target = request.args.get("return_to", "") if explicit else request.headers.get("Referer", "")
        if not target or has_ambiguous_url_characters(target):
            return None
        try:
            parsed = urlsplit(target)
        except ValueError:
            return None
        if explicit and (parsed.scheme or parsed.netloc):
            return None
        if not explicit and parsed.netloc and (parsed.netloc != request.host or parsed.scheme != request.scheme):
            return None
        if parsed.path not in ("/search", "/trash"):
            return None
        return parsed.path + ("?" + parsed.query if parsed.query else "")

    @app.route("/help")
    def help_page():
        return render_template("help.html", back_url=get_back_to_search_url())

    def message_row(email_id, subject, sender, date_str, snippet, has_attachments):
        """Format one message's indexed values for a list row."""
        active = get_active_info(email_id)
        # Only decode MIME-encoded headers if present
        if subject:
            if "=?" in subject:
                subject = decode_header(subject)
        else:
            subject = "(No subject)"

        if sender and "=?" in sender:
            sender = decode_header(sender)

        if snippet and "=?" in snippet:
            snippet = decode_header(snippet)

        # Clean up snippet text (remove CSS, padding chars, etc.)
        if snippet:
            snippet = _clean_snippet_text(snippet)

        # Extract sender name (without email address)
        sender_name, sender_email_parsed = parse_email_address(sender) if sender else ("", "")
        if not sender_name:
            # Fall back to email or full sender string
            sender_name = sender_email_parsed or sender or ""

        return {
            "email_id": email_id,
            "subject": subject,
            "sender": sender,
            "sender_name": sender_name,
            "sender_search_url": sender_search_url(sender_name, sender_email_parsed),
            "date_short": _short_date(date_str, app.config.get("timezone"), app.config.get("date_format")),
            "snippet": snippet,
            "has_attachments": bool(has_attachments),
            "active": active,
            "folders": active["folders"] if active else [],
        }

    def conversation_message_rows(conversation: Conversation) -> list[dict]:
        """Format every message of a conversation, marking the matching ones.

        Copies of one message in several accounts are separate messages, so rows
        name their account when a conversation spans more than one.
        """
        accounts = {message.account for message in conversation.messages}
        some_match = len(conversation.matching) < len(conversation.messages)
        return [
            message_row(m.email_id, m.subject, m.sender, m.date_str, m.snippet, m.has_attachments)
            | {
                "matches": m.email_id in conversation.matching_ids,
                # When every message matches, marking them says nothing.
                "marked": some_match and m.email_id in conversation.matching_ids,
                "account": m.account if len(accounts) > 1 else None,
            }
            for m in conversation.messages
        ]

    def conversation_row(conversation: Conversation) -> dict:
        """Format a conversation as its newest matching message plus a summary."""
        newest = conversation.newest_match
        row = message_row(
            newest.email_id, newest.subject, newest.sender, newest.date_str, newest.snippet, newest.has_attachments
        )
        if len(conversation.messages) == 1:
            return row
        matching = [(m, get_active_info(m.email_id)) for m in conversation.matching]
        # Server mail has no local file to move, so selection leaves it out.
        selectable = [m.email_id for m, active in matching if not (active and active["cached_view"])]
        return row | {
            "first_id": conversation.messages[0].email_id,
            "message_count": len(conversation.messages),
            "matching_count": len(matching),
            "selectable_ids": selectable,
            "participants": _participants(conversation),
            "has_attachments": any(m.has_attachments for m in conversation.messages),
            "active": next((active for _, active in matching if active), None),
            "folders": list(dict.fromkeys(name for _, active in matching if active for name in active["folders"])),
        }

    @app.route("/conversation/<email_id>")
    def conversation_messages(email_id: str):
        """Render the messages of one list row, marked against the list's search."""
        list_url = get_back_to_search_url() or "/search"
        query = parse_qs(urlsplit(list_url).query).get("q", [""])[0].strip()
        infos = get_active_infos()
        try:
            conversation = read_conversation(archive, email_id, query, infos, tz=app.config.get("timezone"))
        except SearchStopped as e:
            return str(e), 503, {"Content-Type": "text/plain; charset=utf-8"}
        if not conversation.messages:
            abort(404)
        return render_template(
            "_conversation_messages.html",
            messages=conversation_message_rows(conversation),
            matching_count=len(conversation.matching),
            conversation_id=email_id,
            list_url=list_url,
        )

    @app.route("/search")
    def search():
        search_start = time.time()
        query = request.args.get("q", "").strip()
        page = request.args.get("page", 1, type=int)
        sort = request.args.get("sort", "date_desc")
        if sort not in ("relevance", "date_desc", "date_asc"):
            sort = "date_desc"
        per_page = app.config["page_size"]

        # Check if query is filter-only (no FTS search terms)
        # Remove known filters to see if any search terms remain
        query_without_filters = query
        for pattern in [
            r"-?\b(?:before|after):[\d/-]+",
            r'\b(?:label|tag):(?:"[^"]*"|\S+)\b',
            r"\b(?:is):(?:active|archived)\b",
        ]:
            query_without_filters = re.sub(pattern, "", query_without_filters, flags=re.IGNORECASE)
        # Also remove orphaned AND
        query_without_filters = re.sub(r"\bAND\b", "", query_without_filters, flags=re.IGNORECASE)
        # Check if there are actual search terms (including field:value FTS queries)
        has_fts_terms = bool(query_without_filters.strip())

        # If no FTS terms, "relevance" doesn't make sense - use date_desc
        if not has_fts_terms and sort == "relevance":
            sort = "date_desc"

        # Server-side pagination: fetch only what we need + 1 to check if more exist
        offset = (page - 1) * per_page

        if verbose:
            print(f"[verbose] Searching for: {query} (page {page}, offset {offset}, sort {sort})", flush=True)
            start = time.time()

        # database.search reports a parse error by returning no rows, which here
        # is indistinguishable from an empty archive. Parse again to get the
        # message — it's a tokenizer over one short string, so it costs nothing.
        parse_error = parse_query(query, tz=app.config.get("timezone")).error

        # Read before searching, so the page notices a download that finishes meanwhile
        downloaded_at = downloads.snapshot()["finished_at"]
        # Read before searching, so results from an older index carry the notice
        index_outdated = archive.db.has_outdated_index()

        # Fetch per_page + 1 to know if there are more results
        conversation_count = None
        show_fts_hint = False
        if parse_error:
            raw_results = []
            search_error = parse_error
        else:
            options = {"limit": per_page + 1, "offset": offset, "sort": sort, "tz": app.config.get("timezone")}
            try:
                if app.config["conversations"]:
                    raw_results, conversation_count = search_conversations(
                        archive, query, get_active_infos(), **options
                    )
                else:
                    raw_results = archive.search(query, **options)
                search_error = None
            except Exception as e:
                raw_results = []
                search_error = str(e)
                # The quoting hint only helps with cryptic FTS5 errors. The other
                # errors already say what's wrong.
                show_fts_hint = not isinstance(e, SearchStopped)
                if verbose:
                    print(f"[verbose] Search error: {e}", flush=True)

        if verbose and not search_error:
            print(f"[verbose] Search took {time.time() - start:.2f}s, {len(raw_results)} results", flush=True)

        # Check if there are more results
        has_more = len(raw_results) > per_page
        if has_more:
            raw_results = raw_results[:per_page]

        if app.config["conversations"]:
            results = [conversation_row(conversation) for conversation in raw_results]
        else:
            results = [
                message_row(msg_id, subject, sender, date_str, snippet, has_attachments)
                for msg_id, _, subject, sender, date_str, snippet, has_attachments in raw_results
            ]

        # A later page can be empty although the search has results
        suggestion = None
        if query and page == 1 and not results and not search_error:
            links = {i["cache_id"]: i["archive_id"] for i in get_active_infos().values() if i["archive_id"]}
            # The search itself is complete, so the page does without a suggestion that takes too long.
            with suppress(SearchStopped), search_time_limit(SEARCH_SECONDS - (time.time() - search_start)):
                suggestion = suggest_query(archive, query, links, tz=app.config.get("timezone"))

        search_time = time.time() - search_start
        return render_template(
            "search.html",
            suggestion=suggestion,
            get_total_emails=get_total_emails,
            query=query,
            results=results,
            conversation_count=conversation_count,
            page=page,
            sort=sort,
            start_idx=offset,
            has_more=has_more,
            has_prev=page > 1,
            search_time=search_time,
            search_error=search_error,
            index_outdated=index_outdated,
            downloaded_at=downloaded_at,
            show_fts_hint=show_fts_hint,
            hide_relevance=not has_fts_terms,
        )

    @app.errorhandler(404)
    def unavailable_message(error):
        if request.endpoint != "view_email":
            return error
        return render_template("email_unavailable.html", back_url=get_back_to_search_url() or "/search"), 404

    def remote_content_state(sender_email, msg):
        """Return whether the sender is trusted and has remote content blocked.

        Remote content loads by default when blocking is off, or when the sender
        is trusted and passed DMARC; the reader's Load and Block actions
        override that. A link from elsewhere, such as one in a message, can
        only block it.
        """
        trusted_senders = app.config.get("trusted_senders", set())
        sender_is_trusted = bool(sender_email) and sender_email.lower() in trusted_senders
        images = request.args.get("images")
        if images == "block":
            images_blocked = True
        elif images == "load" and referer_allowed():
            images_blocked = False
        else:
            sender_is_verified = sender_is_trusted and _passed_dmarc(msg, sender_email)
            images_blocked = app.config["block_images"] and not sender_is_verified
        return sender_is_trusted, images_blocked

    @app.route("/email/<email_id>")
    def view_email(email_id: str):
        # Get email file path from database
        if verbose:
            print(f"[verbose] Looking up email {email_id}...", flush=True)
            start = time.time()
        email_info, filepath = readable_email(email_id)
        file_stat = filepath.stat()
        reader_version = f"{file_stat.st_mtime_ns}:{file_stat.st_size}"
        if verbose:
            print(f"[verbose] DB lookup took {time.time() - start:.2f}s", flush=True)
        is_trashed = email_info[5] is not None  # trashed_at
        active = get_active_info(email_id)
        cached_view = active is not None and active["cached_view"]

        # Get labels from email_labels table, named canonically for display
        labels = (
            []
            if cached_view
            else _label_chips(archive.db.get_labels_for_email(email_id), email_info[4] in archive.db.gmail_accounts)
        )

        # Parse email using EmailParser for proper Korean charset handling
        if verbose:
            start = time.time()

        # Use EmailParser for headers (handles Korean charset properly)
        parsed = EmailParser.parse_file(filepath=filepath)
        subject = parsed.get("subject") or "(No subject)"
        sender = parsed.get("sender", "")
        recipients = parsed.get("recipients", "")
        raw_date = parsed.get("date_str", "")
        local_dt = _to_local_datetime(raw_date, app.config.get("timezone"))
        date = _format_date_long(local_dt, app.config.get("detail_date_format")) if local_dt else raw_date

        # Ensure MIME-encoded headers are fully decoded
        # Parser may return partially decoded or raw MIME strings
        if subject and "=?" in subject:
            subject = decode_header(subject)
        if sender and "=?" in sender:
            sender = decode_header(sender)

        # For body and attachments, we still need to parse the message
        msg = parse_message(filepath.read_bytes())

        email_content = _message_body(msg)

        if verbose:
            print(f"[verbose] Email parsing took {time.time() - start:.2f}s", flush=True)

        email_data = {
            "subject": subject,
            "sender": sender,
            "recipients": recipients,
            "date": date,
            "labels": labels,
            **email_content,
            "is_trashed": is_trashed,
        }

        body_html = email_data.get("body_html")
        cid_images = email_data.get("cid_images", {})

        # Replace cid: references with inline data URIs
        if body_html and cid_images:
            body_html = _inline_cid_images(body_html, cid_images)

        # Sanitize HTML/CSS using DOMPurify sidecar
        needs_padding = True
        supports_dark = False
        if body_html:
            sanitizer = app.config["sanitizer"]
            if verbose:
                print(f"[verbose] Sanitizing HTML ({len(body_html):,} chars)...", flush=True)
            body_html, needs_padding, supports_dark = sanitizer.sanitize(body_html)

        # Parse sender and recipients for clickable links
        sender_name, sender_email = parse_email_address(email_data["sender"])
        recipients_parsed = parse_recipients(email_data["recipients"])

        sender_is_trusted, images_blocked = remote_content_state(sender_email, msg)

        # Always detect remote content so the menu can offer to load or block it
        has_remote_content = bool(body_html) and _has_remote_content(body_html)
        if images_blocked and has_remote_content:
            body_html = _hide_blocked_images(body_html)

        # Extract just the body content for direct embedding
        # (strip <html>, <head>, <body> wrappers since we embed into our page)
        body_attributes = {}
        if body_html:
            body_html, body_attributes = _extract_body_content(body_html)

        # Get back URL if user came from search
        back_url = get_back_to_search_url()

        # Linkify plain text body for clickable URLs and emails
        body_linkified = _linkify(email_data["body"]) if email_data["body"] else ""

        response = make_response(
            render_template(
                "email.html",
                email_id=email_id,
                reader_version=reader_version,
                subject=email_data["subject"],
                sender=email_data["sender"],
                sender_name=sender_name,
                sender_email=sender_email,
                sender_search_url=sender_search_url(sender_name or email_data["sender"], sender_email),
                recipients=email_data["recipients"],
                recipients_parsed=recipients_parsed,
                date=email_data["date"],
                labels=email_data["labels"],
                body=body_linkified,
                body_html=body_html,
                body_attributes=body_attributes,
                attachments=email_data["attachments"],
                has_omitted_parts=email_data["has_omitted_parts"],
                images_blocked=images_blocked,
                has_remote_content=has_remote_content,
                sender_is_trusted=sender_is_trusted,
                needs_padding=needs_padding,
                supports_dark=supports_dark,
                auto_scale=app.config["auto_scale"],
                back_url=back_url,
                is_trashed=email_data.get("is_trashed", False),
                active=active,
                cached_view=cached_view,
            )
        )
        response.headers["Content-Security-Policy"] = IMAGE_BLOCKING_CSP if images_blocked else MESSAGE_CSP
        return response

    def label_response(action):
        """Run a label read or write, answering archive errors with a JSON message."""
        try:
            return action()
        except FileNotFoundError:
            return {"error": "Archived message file is unavailable."}, 404
        except ValueError as error:
            return {"error": str(error)}, 400
        except (OSError, sqlite3.Error):
            return {"error": "Labels could not be read or saved. Please try again."}, 503

    # Flask sends HEAD to the GET view and the CSRF check exempts it, so the
    # write gets its own POST-only view.
    @app.get("/labels/<email_id>")
    def local_labels(email_id: str):
        """Return the labels owned by an archived copy."""
        return label_response(lambda: {"labels": archive.get_local_labels(email_id)})

    @app.post("/labels/<email_id>")
    def save_local_labels(email_id: str):
        """Replace the labels owned by an archived copy."""

        def save():
            data = request.get_json(silent=True)
            if not isinstance(data, dict) or "labels" not in data:
                return {"error": "Provide a list of labels."}, 400
            return {"indexed": archive.set_local_labels(email_id, data["labels"])}

        return label_response(save)

    @app.route("/print/<email_id>")
    def print_email(email_id: str):
        """Show the message as PDF export presents it and open the print dialog.

        Browsers do not paginate a frame, so the reader prints from this page,
        where the message is embedded directly and only it shares the page.
        """
        from ownmail.message_render import render_message_document

        _, filepath = readable_email(email_id)
        raw = filepath.read_bytes()
        sender = EmailParser.parse_file(content=raw).get("sender", "")
        msg = parse_message(raw)
        _, images_blocked = remote_content_state(parse_email_address(decode_header(sender))[1], msg)
        try:
            document = render_message_document(
                raw,
                app.config["sanitizer"],
                app.jinja_env.get_template("pdf.html"),
                images_blocked=images_blocked,
                print_page=True,
            )
        except OSError:
            return "This message could not be prepared for printing. Reload to retry.", 503
        response = make_response(document)
        response.headers["Content-Security-Policy"] = IMAGE_BLOCKING_CSP if images_blocked else MESSAGE_CSP
        return response

    @app.route("/raw/<email_id>")
    def view_raw(email_id: str):
        """Show the original .eml file with filepath."""
        email_info, filepath = readable_email(email_id)
        filename = email_info[1]

        # Read file content
        with open(filepath, "rb") as f:
            content = f.read().decode("utf-8", errors="replace")

        # Render HTML page with filepath and content
        from markupsafe import escape

        return f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Raw Email - {escape(filename)}</title>
    <link rel="icon" type="image/vnd.microsoft.icon" sizes="16x16 32x32 48x48" href="/favicon.ico?v=2">
    <style>
        body {{ font-family: monospace; margin: 0; padding: 20px; background: #f5f5f5; }}
        .ownmail-filepath {{ background: #fff; padding: 10px 15px; border: 1px solid #ddd; border-radius: 4px; margin-bottom: 15px; word-break: break-all; font-size: 13px; }}
        .ownmail-filepath-label {{ color: #666; font-size: 11px; margin-bottom: 5px; }}
        .ownmail-content {{ background: #fff; padding: 15px; border: 1px solid #ddd; border-radius: 4px; white-space: pre-wrap; font-size: 12px; line-height: 1.4; overflow-x: auto; word-break: break-all; }}
        @media (max-width: 600px) {{
            body {{ padding: 10px; }}
            .ownmail-filepath {{ padding: 8px 10px; font-size: 11px; }}
            .ownmail-content {{ padding: 10px; font-size: 11px; }}
        }}
    </style>
</head>
<body>
    <div class="ownmail-filepath">
        <div class="ownmail-filepath-label">File path:</div>
        {escape(str(filepath))}
    </div>
    <div class="ownmail-content">{escape(content)}</div>
</body>
</html>"""

    @app.route("/download/<email_id>")
    def download_eml(email_id: str):
        """Download the original .eml file."""
        _, filepath = readable_email(email_id)

        # Use the original filename or generate one from email_id
        download_name = filepath.name
        return send_file(filepath, as_attachment=True, download_name=download_name)

    # The trailing name is decorative — the index picks the part. It is there
    # because a previewing browser titles the tab, and defaults "save as", from
    # the last path segment, which was otherwise the bare index.
    @app.route("/attachment/<email_id>/<int:index>")
    @app.route("/attachment/<email_id>/<int:index>/<path:name>")
    def download_attachment(email_id: str, index: int, name: str = None):
        # Get email file path
        _, filepath = readable_email(email_id)

        # Parse email and find attachment
        msg = parse_message(filepath.read_bytes())

        parts = _attachment_parts(msg, read_lone_file(msg))
        if index >= len(parts):
            abort(404)
        part = parts[index]

        # Extract filename with proper charset handling
        att_filename = extract_attachment_filename(part)

        # ?download is the explicit save action; otherwise render
        # in the browser when the format is one we serve inline.
        inline_type = None if "download" in request.args else _inline_content_type(part)

        # Send directly from memory
        import io

        response = send_file(
            io.BytesIO(_attachment_bytes(part)),
            # Downloads deliberately go out as octet-stream: the
            # type the message claims is not worth trusting, and
            # the filename already carries the extension.
            mimetype=inline_type or "application/octet-stream",
            as_attachment=inline_type is None,
            download_name=att_filename,
        )
        if inline_type:
            # Set explicitly: werkzeug appends a charset of its own
            # to any text/* mimetype, which would leave two.
            response.headers["Content-Type"] = inline_type
            response.headers["Content-Security-Policy"] = ATTACHMENT_CSP
        return response

    @app.route("/settings", methods=["GET"])
    def settings_page():
        """Show settings page with current configuration."""
        config_path = app.config.get("config_path")
        web_config = {}
        if config_path:
            try:
                from ownmail.yaml_util import load_yaml

                web_config = web_section(load_yaml(config_path))
            except Exception:
                pass
        return render_settings(web_config)

    def render_settings(web_config, error=None):
        """Show the settings form filled from web_config, with why a save failed."""
        current = {
            "page_size": web_config.get("page_size", 20),
            "block_images": web_config.get("block_images", True),
            "auto_scale": web_config.get("auto_scale", True),
            "conversations": web_config.get("conversations", True),
            "date_format": web_config.get("date_format", ""),
            "detail_date_format": web_config.get("detail_date_format", ""),
            "timezone": web_config.get("timezone", ""),
            "brand_name": web_config.get("brand_name", "ownmail"),
            "trusted_senders": web_config.get("trusted_senders", []),
        }
        server_timezone = _get_server_timezone_name()
        server_offset = _get_timezone_offset(server_timezone)
        server_tz_label = f"(UTC{server_offset}) {server_timezone}" if server_offset else server_timezone
        return render_template(
            "settings.html",
            settings=current,
            config_path=app.config.get("config_path") or "(not set)",
            error=error,
            saved=request.args.get("saved") == "1",
            server_timezone=server_tz_label,
            timezone_list=_get_timezone_list_with_offsets(),
            downloads=downloads.snapshot(),
            download_intervals=DOWNLOAD_INTERVALS,
        )

    @app.route("/settings", methods=["POST"])
    @serialize_config_writes
    def save_settings():
        """Save settings to config.yaml and update in-memory config."""
        from ownmail.yaml_util import load_yaml

        config_path = app.config.get("config_path")
        if not config_path:
            return redirect("/settings")

        # Update settings from form
        try:
            page_size = int(request.form.get("page_size", 20))
            if page_size < 1:
                page_size = 1
            elif page_size > 500:
                page_size = 500
        except (ValueError, TypeError):
            page_size = 20
        # Trusted senders: textarea, one per line
        trusted_raw = request.form.get("trusted_senders", "")
        trusted_list = [s.strip().lower() for s in trusted_raw.splitlines() if s.strip()]
        settings = {
            "page_size": page_size,
            "block_images": request.form.get("block_images") == "on",
            "auto_scale": request.form.get("auto_scale") == "on",
            "conversations": request.form.get("conversations") == "on",
            "date_format": request.form.get("date_format", "").strip() or None,
            "detail_date_format": request.form.get("detail_date_format", "").strip() or None,
            "timezone": request.form.get("timezone", "").strip() or None,
            "brand_name": request.form.get("brand_name", "").strip() or "ownmail",
            "trusted_senders": trusted_list,
        }

        # A config that cannot be read may still hold the archive location and
        # sources, so it must never be replaced.
        try:
            config_data = load_yaml(config_path)
            web_section(config_data).update(settings)
            save_web_config(config_data, config_path)
        except Exception as e:
            if verbose:
                print(f"[verbose] Error saving settings: {e}", flush=True)
            error = "Settings were not saved. Check the configuration file and its permissions, then retry."
            return render_settings(settings, error), 500

        timezone_name = settings["timezone"] or ""
        app.config.update(
            settings,
            timezone=resolve_timezone(timezone_name),
            timezone_name=timezone_name,
            trusted_senders=set(trusted_list),
        )

        return redirect("/settings?saved=1")

    # ── Trash routes ─────────────────────────────────────────────────────

    @app.route("/trash")
    def view_trash():
        """View trashed emails."""
        rows = archive.db.get_trashed_emails(limit=200)
        tz = app.config.get("timezone")
        expiry_days = app.config.get("trash_expiry_days", 30)

        results = []
        for row in rows:
            email_id, filename, subject, sender, date_str, snippet, trashed_at, original_filename, has_attachments = row

            # Decode MIME headers if present
            if subject and "=?" in subject:
                subject = decode_header(subject)
            if sender and "=?" in sender:
                sender = decode_header(sender)
            if snippet and "=?" in snippet:
                snippet = decode_header(snippet)

            # Clean up snippet
            if snippet:
                snippet = _clean_snippet_text(snippet)

            # Extract sender name (without email address)
            sender_name, sender_email_parsed = parse_email_address(sender) if sender else ("", "")
            if not sender_name:
                sender_name = sender_email_parsed or sender or ""

            results.append(
                {
                    "email_id": email_id,
                    "subject": subject or "(No subject)",
                    "sender": sender,
                    "sender_name": sender_name,
                    "sender_search_url": sender_search_url(sender_name, sender_email_parsed),
                    "snippet": snippet,
                    "has_attachments": bool(has_attachments),
                    "date_short": _short_date(date_str, tz, app.config.get("date_format")),
                }
            )

        return render_template(
            "trash.html",
            results=results,
            expiry_days=expiry_days,
        )

    def posted_ids():
        """Return the message IDs of a bulk action, each once."""
        ids = request.form.get("ids", "")
        return list(dict.fromkeys(eid.strip() for eid in ids.split(",") if eid.strip()))

    def move_email(move, email_id):
        """Move an email into or out of trash, and return the HTTP status."""
        try:
            return 204 if move(email_id) else 404
        except (OSError, LockHeld, sqlite3.Error) as error:
            print(f"⚠️ Could not move {printable(email_id)}: {printable(error)}", flush=True)
            return 503 if is_database_failure(error) else 409

    def move_emails(move):
        """Move the posted emails into or out of trash, and go on after one that fails.

        An error of the whole database would fail for the others too, so it ends the run.
        """
        email_ids = posted_ids()
        moved = 0
        for email_id in email_ids:
            status = move_email(move, email_id)
            if status == 503:
                break
            moved += status == 204
        if kept := len(email_ids) - moved:
            return f"{kept} of {len(email_ids)} messages were not moved.", 409
        return "", 204

    @app.route("/trash/<email_id>", methods=["POST"])
    def trash_email(email_id: str):
        """Move an email to trash."""
        status = move_email(archive.trash_email, email_id)
        if status != 204:
            abort(status)
        return "", 204

    @app.route("/restore/<email_id>", methods=["POST"])
    def restore_email(email_id: str):
        """Restore an email from trash."""
        status = move_email(archive.restore_email, email_id)
        if status != 204:
            abort(status)
        return "", 204

    @app.route("/trash-bulk", methods=["POST"])
    def trash_bulk():
        """Trash multiple emails."""
        return move_emails(archive.trash_email)

    @app.route("/restore-bulk", methods=["POST"])
    def restore_bulk():
        """Restore multiple emails from trash."""
        return move_emails(archive.restore_email)

    @app.route("/delete-forever", methods=["POST"])
    def delete_forever():
        """Permanently delete emails that are in trash."""
        email_ids = posted_ids()
        kept = len(email_ids) - archive.permanently_delete_emails(email_ids) if email_ids else 0
        if kept:
            return f"{kept} of {len(email_ids)} messages were not fully deleted.", 409
        return "", 204

    @app.route("/empty-trash", methods=["POST"])
    def empty_trash():
        """Permanently delete all trashed emails."""
        archive.empty_trash(expired_only=False)
        if kept := archive.db.get_trash_count():
            return f"{kept} messages were not fully deleted.", 409
        return redirect("/trash")

    @app.route("/trust-sender", methods=["POST"])
    @serialize_config_writes
    def trust_sender():
        """Add a sender to the trusted senders list in config.yaml."""
        sender_email = request.form.get("email", "").strip().lower()
        redirect_to = request.form.get("redirect", "/")
        if not is_local_path(redirect_to):
            redirect_to = "/"

        if not sender_email:
            return redirect(redirect_to)

        config_path = app.config.get("config_path")
        if not config_path:
            # No config path, just update in-memory
            app.config["trusted_senders"].add(sender_email)
            return redirect(redirect_to)

        try:
            # Read current config
            from ownmail.yaml_util import load_yaml

            config_data = load_yaml(config_path)

            # Add to trusted_senders
            web_config = web_section(config_data)
            trusted_list = web_config.setdefault("trusted_senders", [])
            if sender_email not in trusted_list:
                trusted_list.append(sender_email)

                # Write back
                save_web_config(config_data, config_path)

                if verbose:
                    print(f"[verbose] Added trusted sender: {sender_email}", flush=True)
            # Also restore process state when the preference was already saved.
            app.config["trusted_senders"].add(sender_email)
        except Exception as e:
            if verbose:
                print(f"[verbose] Error updating config: {e}", flush=True)
            return {
                "status": "error",
                "message": "Could not save trusted-sender preference. Check the configuration file and permissions, then retry.",
            }, 500

        # Return JSON for AJAX, redirect for form submit
        if redirect_to == "/":
            return {"status": "ok"}
        return redirect(redirect_to)

    @app.route("/untrust-sender", methods=["POST"])
    @serialize_config_writes
    def untrust_sender():
        """Remove a sender from the trusted senders list."""
        sender_email = request.form.get("email", "").strip().lower()

        if not sender_email:
            return {"status": "error", "message": "No email provided"}

        # Revoke trust immediately, even if saving fails.
        app.config["trusted_senders"].discard(sender_email)

        config_path = app.config.get("config_path")
        if config_path:
            try:
                # Read current config
                from ownmail.yaml_util import load_yaml

                config_data = load_yaml(config_path)

                # Remove from trusted_senders
                web_config = web_section(config_data)
                trusted_list = web_config.get("trusted_senders", [])
                if sender_email in trusted_list:
                    trusted_list.remove(sender_email)

                    # Write back
                    save_web_config(config_data, config_path)

                    if verbose:
                        print(f"[verbose] Removed trusted sender: {sender_email}", flush=True)
            except Exception as e:
                if verbose:
                    print(f"[verbose] Error updating config: {e}", flush=True)
                return {
                    "status": "error",
                    "message": "Sender is untrusted for this server session, but the change was not saved. "
                    "Check the configuration file and permissions, then retry.",
                }, 500

        return {"status": "ok"}

    return app


def run_server(
    archive: EmailArchive,
    host: str = "127.0.0.1",
    port: int = 8080,
    debug: bool = False,
    verbose: bool = False,
    block_images: bool = False,
    page_size: int = 20,
    trusted_senders: list = None,
    config_path: str = None,
    date_format: str = None,
    auto_scale: bool = True,
    brand_name: str = "ownmail",
    display_timezone: str = None,
    detail_date_format: str = None,
    open_browser: bool = True,
    reload: bool = False,
    allowed_hosts: list = None,
    allowed_origins: list = None,
    conversations: bool = True,
    sign_in=None,
) -> None:
    """Run the web server.

    Args:
        archive: EmailArchive instance
        host: Host to bind to
        port: Port to listen on
        debug: Enable debug mode
        verbose: Enable request timing logs
        block_images: Block remote content by default
        page_size: Number of results per page
        trusted_senders: Email addresses whose remote content loads after a DMARC pass
        config_path: Path to config.yaml for updating trusted senders
        date_format: strftime format for search result dates (default: "%b %d, %Y")
        auto_scale: Scale down wide emails to fit viewport
        brand_name: Custom branding name shown in header
        display_timezone: IANA timezone name (default: server local)
        detail_date_format: strftime format for message view dates (default: "%a, %d %b %Y %H:%M:%S")
        open_browser: Open the web interface in a browser once the server is up
        reload: Reload Python source and templates without enabling debug mode
        allowed_hosts: Host names and addresses browsers use (default: loopback names)
        allowed_origins: Browser origins for state-changing requests, such as an
            HTTPS proxy's (default: http:// with each allowed host)
        conversations: List one row per conversation instead of one per message
        sign_in: SignIn that every request must pass, behind an HTTPS proxy on
            this computer (default: no sign-in)
    """
    if sign_in:
        problem = None
        if host not in ("127.0.0.1", "localhost", "::1"):
            problem = "Sign-in needs a loopback --host. Other devices must connect through the HTTPS proxy."
        elif debug or reload:
            problem = "Sign-in cannot be used with --debug or --reload."
        elif allowed_hosts or allowed_origins:
            problem = "Sign-in accepts only its own address. Remove the allowed hosts and origins."
        if problem:
            print(f"   ERROR: {problem}")
            raise SystemExit(1)
        allowed_hosts, allowed_origins = [sign_in.host], [sign_in.origin]
    if debug and host not in ("127.0.0.1", "localhost", "::1"):
        print("   ERROR: --debug cannot be used with non-localhost --host")
        print("   The Werkzeug debugger allows remote code execution.")
        raise SystemExit(1)
    hosts_configured = bool(allowed_hosts)
    try:
        allowed_hosts = resolve_allowed_hosts(allowed_hosts, port)
        allowed_origins = resolve_allowed_origins(allowed_origins)
    except ValueError as error:
        print(f"   ERROR: {error}")
        raise SystemExit(1) from None

    # Start HTML sanitizer sidecar (DOMPurify via Node.js)
    import signal

    from ownmail.sanitizer import SETUP_COMMAND, HtmlSanitizer

    sanitizer = HtmlSanitizer(verbose=verbose)
    # Serving never runs npm; ownmail setup installs the dependencies beforehand.
    sanitizer.start(install=False)
    if not sanitizer.available:
        print("\n❌ HTML sanitizer failed to start.")
        for line in sanitizer.error.splitlines():
            print(f"   {line}")
        print(f"   For pipx installs, repair the environment with: pipx reinstall ownmail, then {SETUP_COMMAND}")
        print("   Refusing to serve without sanitization.\n")
        raise SystemExit(1)

    app = create_app(
        archive,
        verbose=verbose,
        block_images=block_images,
        page_size=page_size,
        trusted_senders=trusted_senders,
        config_path=config_path,
        date_format=date_format,
        auto_scale=auto_scale,
        brand_name=brand_name,
        sanitizer=sanitizer,
        display_timezone=display_timezone,
        detail_date_format=detail_date_format,
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
        conversations=conversations,
        sign_in=sign_in,
    )
    if reload:
        app.jinja_env.auto_reload = True

    print(f"\n🌐 {brand_name} web interface")
    print(f"   Running at: http://{host}:{port}")
    print(f"   Page size: {page_size}")
    print(f"   Allowed hosts: {', '.join(allowed_hosts)}")
    if allowed_origins:
        print(f"   Allowed origins: {', '.join(allowed_origins)}")
    if host not in ("127.0.0.1", "localhost", "::1"):
        print("\n   ⚠️  WARNING: Binding to non-localhost address!")
        print("   Your email archive will be accessible to anyone on the network.")
        print("   Consider using --host 127.0.0.1 instead.")
        if not hosts_configured:
            print("   Only loopback Host names are accepted; add the address other devices use to web.allowed_hosts.")
        print()
        if reload:
            print("   ⚠️  WARNING: --reload is meant for local development.")
            print("   Source changes restart a server that other devices can reach.\n")
    if verbose:
        print("   Verbose logging enabled")
    if block_images:
        print("   Remote content blocked by default")
    if trusted_senders:
        print(f"   Trusted senders: {len(trusted_senders)}")
    if sign_in:
        print(f"   Passkey sign-in required at {sign_in.origin}")
    print("   HTML sanitization enabled (DOMPurify)")
    print("   Press Ctrl+C to stop\n")

    # The supervisor survives reloads; its children must not open more tabs.
    if open_browser and os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        url = sign_in.origin if sign_in else browser_url(host, port, allowed_hosts)
        if url:
            threading.Timer(1.0, lambda: webbrowser.open(url)).start()
        else:
            print("   Browser not opened: no allowed host reaches this address and port.\n")

    previous_sigterm = None
    if threading.current_thread() is threading.main_thread():

        def stop_server(signum, frame):
            raise SystemExit(0)

        # Detached downloads need the same cleanup on SIGTERM as on Ctrl-C.
        previous_sigterm = signal.signal(signal.SIGTERM, stop_server)

    try:
        if not (reload or debug) or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
            app.extensions["downloads"].start_scheduler()
        if sign_in:
            sign_in.serve(app, host, port)
        else:
            app.run(host=host, port=port, debug=debug, use_reloader=reload or debug)
    finally:
        try:
            app.extensions["downloads"].stop()
        finally:
            try:
                sanitizer.stop()
            finally:
                if previous_sigterm is not None:
                    signal.signal(signal.SIGTERM, previous_sigterm)
