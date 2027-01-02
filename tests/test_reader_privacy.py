"""Response headers, sender verification, message links and attachment names."""

import json
import mimetypes
import re
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from lxml import html

from ownmail.web import ATTACHMENT_CSP, FRAME_CSP, IMAGE_BLOCKING_CSP, MESSAGE_CSP
from tests import test_reader_spacing
from tests.conftest import create_test_app, mock_archive_db

spacing_sanitizer = test_reader_spacing.spacing_sanitizer

SANITIZER_DIRECTORY = Path(__file__).parents[1] / "ownmail" / "sanitizer"
REMOTE_IMAGE = b'<img src="https://fixture.test/real.png">'


@pytest.fixture
def reader(tmp_path):
    def create(raw, **options):
        (tmp_path / "m.eml").write_bytes(raw)
        archive = MagicMock()
        archive.archive_dir = tmp_path
        archive.db = mock_archive_db()
        archive.db.get_email_by_id.return_value = ("m", "m.eml", None, None, None, None)
        archive.search.return_value = []
        return create_test_app(archive, **options).test_client()

    return create


def html_message(headers=b"", body=REMOTE_IMAGE):
    return headers + b"From: Sender <sender@example.com>\r\nContent-Type: text/html\r\n\r\n" + body


@pytest.mark.parametrize(
    ("path", "status", "policy"),
    [
        ("/search", 200, MESSAGE_CSP),
        ("/", 302, MESSAGE_CSP),
        ("/trash", 200, MESSAGE_CSP),
        ("/settings", 200, MESSAGE_CSP),
        ("/raw/m", 200, MESSAGE_CSP),
        ("/download/m", 200, MESSAGE_CSP),
        ("/missing", 404, MESSAGE_CSP),
        ("/static/style.css", 200, MESSAGE_CSP),
        ("/email/m?images=load", 200, MESSAGE_CSP),
        ("/email/m?images=block", 200, IMAGE_BLOCKING_CSP),
        ("/print/m?images=load", 200, MESSAGE_CSP),
    ],
)
def test_responses_restrict_scripts_frames_and_referrers(reader, path, status, policy):
    response = reader(html_message()).get(path, headers={"Referer": "http://localhost/"})
    assert response.status_code == status
    assert response.headers.getlist("Content-Security-Policy") == [f"{policy}; {FRAME_CSP}"]
    assert response.headers["Referrer-Policy"] == "same-origin"
    assert response.headers["X-Content-Type-Options"] == "nosniff"


ATTACHMENT = b'Content-Type: application/zip\r\nContent-Disposition: attachment; filename="a.zip"\r\n\r\ndata'


@pytest.mark.parametrize(
    "path",
    ["/", "/search", "/trash", "/settings", "/help", "/email/m", "/print/m", "/raw/m", "/download/m", "/attachment/m/0"]
    + ["/downloads", "/csrf-token", "/manifest.webmanifest", "/missing"],
)
def test_responses_stay_out_of_caches_and_look_up_no_hosts(reader, path):
    response = reader(ATTACHMENT).get(path)
    assert response.status_code == {"/": 302, "/missing": 404}.get(path, 200)
    assert response.headers.getlist("Cache-Control") == ["no-store"]
    assert response.headers["X-DNS-Prefetch-Control"] == "off"


def test_an_internal_error_stays_out_of_caches(reader):
    client = reader(ATTACHMENT)
    client.application.config["archive"].db.get_email_by_id.side_effect = RuntimeError
    response = client.get("/raw/m")
    assert response.status_code == 500
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("path", ["/static/style.css", "/favicon.ico"])
def test_static_files_stay_cacheable(reader, path):
    response = reader(ATTACHMENT).get(path)
    assert response.status_code == 200
    assert "no-store" not in response.headers.get("Cache-Control", "")


def test_templates_have_no_inline_script():
    """The script policy of every page would stop it. The sign-in page has a policy and a nonce of its own."""
    templates = Path(__file__).parents[1] / "ownmail" / "templates"
    checked = [path for path in templates.glob("*.html") if path.name != "passkey.html"]
    assert len(checked) > 10
    for path in checked:
        source = path.read_text()
        assert not re.findall(r"<script(?! src=| type=\"application/json\")", source), path.name
        assert not re.findall(r"\son[a-z]+=", source), path.name


@pytest.mark.parametrize("path", ["/email/m", "/print/m"])
@pytest.mark.parametrize(
    ("headers", "loads"),
    [
        ({"Referer": "http://localhost/email/m", "Sec-Fetch-Site": "same-origin"}, True),
        ({"Referer": "http://localhost/email/m"}, True),  # A browser on plain HTTP
        ({}, False),
        ({"Sec-Fetch-Site": "none"}, False),  # The address bar or a mail program
        ({"Sec-Fetch-Site": "same-origin"}, False),  # A link in a message, which has rel=noreferrer
        ({"Referer": "https://other.test/", "Sec-Fetch-Site": "cross-site"}, False),
        ({"Referer": "http://localhost:3000/", "Sec-Fetch-Site": "same-site"}, False),
        ({"Referer": "http://[", "Sec-Fetch-Site": "cross-site"}, False),
    ],
)
def test_only_the_reader_itself_can_load_remote_content(reader, path, headers, loads):
    response = reader(html_message(), block_images=True).get(
        f"{path}?images=load", headers={"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document", **headers}
    )
    assert response.status_code == 200
    assert response.headers["Content-Security-Policy"].startswith(MESSAGE_CSP if loads else IMAGE_BLOCKING_CSP)
    if path == "/email/m":
        assert bool(html.fromstring(response.data).xpath("//*[@id='load-images-btn']")) is not loads


def test_scripts_and_stylesheets_ignore_the_types_the_system_registers(reader, monkeypatch):
    # The registry on Windows can call them text/plain, which a browser refuses with nosniff.
    mimetypes.guess_type("load.js")  # The first lookup builds the table patched below.
    for extension in (".js", ".css"):
        monkeypatch.setitem(mimetypes.types_map, extension, "text/plain")
    client = reader(html_message())
    assert client.get("/static/message-print.js").mimetype == "text/javascript"
    assert client.get("/static/style.css").mimetype == "text/css"


def test_rejected_requests_refuse_foreign_frames(reader):
    client = reader(html_message())
    rejected_host = client.get("/search", headers={"Host": "other.test"})
    rejected_post = client.post("/settings", headers={"Origin": "https://other.test"})
    assert (rejected_host.status_code, rejected_post.status_code) == (400, 403)
    for response in (rejected_host, rejected_post):
        assert response.headers["Content-Security-Policy"] == f"{MESSAGE_CSP}; {FRAME_CSP}"
        assert response.headers["Cache-Control"] == "no-store"


def test_inline_attachment_keeps_its_sandbox(reader):
    raw = b'Content-Type: application/pdf\r\nContent-Disposition: attachment; filename="a.pdf"\r\n\r\n%PDF'
    response = reader(raw).get("/attachment/m/0")
    assert response.headers["Content-Security-Policy"] == f"{ATTACHMENT_CSP}; {FRAME_CSP}"


def results(value):
    return b"Authentication-Results: " + value + b"\r\n"


PASS = b"mx.example.net; dmarc=pass header.from=example.com"


@pytest.mark.parametrize(
    "headers",
    [
        results(PASS),
        results(b"mx.example.net; spf=fail smtp.mailfrom=x.test;\r\n DMARC=Pass (p=NONE) header.from=Example.COM"),
        results(b"mx.example.net; dmarc = pass header.from =\r\n example.com"),
        results(b'mx.example.net; dmarc=pass reason="p=none; aligned" header.from=example.com'),
        # Some servers put semicolons in comments.
        results(b"mx.example.net; dmarc=pass (p=none; dis=none) header.from=example.com"),
        results(b"mx.example.net; dmarc=pass header.from=sender@example.com"),
        results(b"mx.example.net; dmarc=pass header.from=<sender@example.com> (p=none dis=none)"),
        # The sender can write any header below the receiving server's.
        results(PASS) + results(b"mx.example.net; dmarc=fail header.from=example.com"),
    ],
)
def test_trusted_sender_that_passed_dmarc_loads_images(reader, headers):
    client = reader(html_message(headers), block_images=True, trusted_senders=["sender@example.com"])
    for path in ("/email/m", "/print/m"):
        assert client.get(path).headers["Content-Security-Policy"].startswith(MESSAGE_CSP)


@pytest.mark.parametrize(
    "headers",
    [
        b"",
        results(b"mx.example.net; spf=pass smtp.mailfrom=example.com; dkim=pass header.d=example.com"),
        results(b"mx.example.net; dmarc=fail (p=NONE) header.from=example.com"),
        results(b"mx.example.net; dmarc=none header.from=example.com"),
        results(b"mx.example.net; dmarc=temperror header.from=example.com"),
        results(b"mx.example.net; dmarc=none") + results(PASS),
        # The pass belongs to another domain, or to none.
        results(b"mx.example.net; dmarc=pass header.from=ample.com"),
        results(b"mx.example.net; dmarc=pass header.from=mail.example.com"),
        results(b"mx.example.net; dmarc=pass header.from="),
        results(b"mx.example.net; dmarc=pass header.from=sender@"),
        results(b"mx.example.net; dmarc=pass header.from=<sender@example.com>@x.test"),
        results(b"mx.example.net; dmarc=pass header.from=a@x.test@example.com"),
        results(b"mx.example.net; dmarc=pass header.from=a@x.test,sender@example.com"),
        results(b'mx.example.net; dmarc=pass header.from="example.com"'),
        results(b"mx.example.net; dmarc=pass"),
        results(b"mx.example.net; dmarc=pass header.from=x.test header.from=example.com"),
        results(PASS + b" header.from=x.test"),
        results(b"mx.example.net; dmarc=fail header.from=example.com; " + PASS[16:]),
        results(PASS + b"; dmarc=fail header.from=example.com"),
        # The server copied text the sender chose, such as the envelope address.
        results(b'mx.example.net; spf=none smtp.mailfrom="; ' + PASS[16:] + b' ;"@x.test'),
        results(b"mx.example.net; spf=none (; " + PASS[16:] + b" ;) smtp.mailfrom=x.test"),
        results(b'mx.example.net; spf=none ("); ' + PASS[16:] + b' ;"@x.test) smtp.mailfrom=x.test'),
        results(b'mx.example.net; spf=none (\\"); ' + PASS[16:] + b'; (\\"@x.test) smtp.mailfrom=x.test'),
        results(b"mx.example.net; spf=none (\\); " + PASS[16:] + b" ;) smtp.mailfrom=x.test"),
        results(
            b'mx.example.net; dkim=fail (a") header.d=x.test; dmarc=fail header.from=example.com; spf=none smtp.mailfrom="); '
            + PASS[16:]
            + b'; ("@x.test; arc=fail (b")'
        ),
        results(b'mx.example.net; spf=none (a "); ' + PASS[16:] + b'; ("@x.test) smtp.mailfrom=x.test'),
        # Python decodes this address into a result of its own.
        results(
            b"mx.example.net; spf=pass smtp.mailfrom==?utf-8?q?x=3B_dmarc=3Dpass_header.from=3Dexample.com_=3B?=@x.test"
        ),
        results(
            b'mx.example.net; dkim=fail (a") header.d=x.test; spf=none (b "); '
            + PASS[16:]
            + b'; x="@x.test) smtp.helo=x.test; dmarc=fail header.from=example.com; arc=fail (c")'
        ),
        results(b"mx.example.net; " + PASS[16:] + b'; spf=none smtp.mailfrom="x.test'),
        results(b"mx.example.net; " + PASS[16:] + b"; spf=none (x.test"),
    ],
)
def test_trusted_sender_without_a_dmarc_pass_waits_for_a_click(reader, headers):
    client = reader(html_message(headers), block_images=True, trusted_senders=["sender@example.com"])
    for path in ("/email/m", "/print/m"):
        assert client.get(path).headers["Content-Security-Policy"].startswith(IMAGE_BLOCKING_CSP)
        loaded = client.get(f"{path}?images=load", headers={"Referer": "http://localhost/"})
        assert loaded.headers["Content-Security-Policy"].startswith(MESSAGE_CSP)
    assert "address is not verified" in client.get("/email/m").get_data(as_text=True)


def test_dmarc_pass_for_the_organization_covers_its_subdomains(reader):
    raw = results(PASS) + b"From: a@Mail.Example.com\r\nContent-Type: text/html\r\n\r\n" + REMOTE_IMAGE
    client = reader(raw, block_images=True, trusted_senders=["a@mail.example.com"])
    assert client.get("/email/m").headers["Content-Security-Policy"].startswith(MESSAGE_CSP)


@pytest.mark.parametrize("headers", [b"", results(PASS)])
def test_reader_that_blocks_images_sees_no_reason_about_the_sender(reader, headers):
    client = reader(html_message(headers), block_images=False, trusted_senders=["sender@example.com"])
    assert "Remote content is blocked." in client.get("/email/m?images=block").get_data(as_text=True)


def test_unverified_sender_blocks_nothing_when_blocking_is_off(reader):
    client = reader(html_message(results(b"mx.example.net; dmarc=fail")), block_images=False)
    assert client.get("/email/m").headers["Content-Security-Policy"].startswith(MESSAGE_CSP)


# Forms in which a browser reads a URL from the reader instead of another host
READER_URLS = ["/settings", "x.png", "?query", "#fragment", "https:/settings", "HTTP:settings"]
OTHER_URLS = ["https://t.test/x.png", "HTTP://t.test/x.png", "//t.test/x.png", "data:image/png;base64,AA"]


@pytest.mark.parametrize(
    "markup",
    [
        '<img src="{}">',
        '<img srcset="{} 1x">',
        '<img srcset="https://t.test/a.png, {} 2x">',
        '<img srcset="https://t.test/a.png (,data:,x),{} 2x">',
        '<picture><source srcset="{}"><img alt=""></picture>',
        '<video src="{}"></video>',
        '<video poster="{}"></video>',
        '<audio><source src="{}"></audio>',
        '<video><track src="{}"></video>',
        '<input type="image" src="{}">',
        '<table background="{}"><tr><td>Cell</td></tr></table>',
        '<p style="background:url({})">Text</p>',
        "<p style=\"background:URL( '{}' )\">Text</p>",
        "<p style=\"--a:url('{}');background:var(--a)\">Text</p>",
        "<p style=\"background:image-set('{}' 1x)\">Text</p>",
        "<style>p {{background:url({})}}</style><p>Text</p>",
        "<style>@media print {{p {{background:-webkit-image-set(url('{}') 1x)}}}}</style><p>Text</p>",
        "<style>@font-face {{font-family:X;src:url('{}')}}</style><p>Text</p>",
    ],
)
def test_message_content_never_loads_from_the_reader(spacing_sanitizer, markup):
    for url in READER_URLS:
        clean, _, _ = spacing_sanitizer.sanitize(markup.format(url))
        assert url not in clean.replace("https://t.test/a.png", ""), url
        assert ("https://t.test/a.png" in clean) == ("https://t.test/a.png" in markup), url
    for url in OTHER_URLS:
        clean, _, _ = spacing_sanitizer.sanitize(markup.format(url))
        assert url in clean, url


def test_tab_in_a_scheme_does_not_hide_a_reader_url(spacing_sanitizer):
    # Without the tab, "https:settings" is a relative URL.
    assert "settings" not in spacing_sanitizer.sanitize('<img src="ht&#9;tps:settings">')[0]


@pytest.mark.parametrize(
    "url", ["ht&#9;tps://t.test/x.png", "&#1;https://t.test/x.png", r"\\t.test/x.png", r"http:\\t.test/x.png"]
)
def test_other_host_stays_in_forms_only_a_browser_accepts(spacing_sanitizer, url):
    assert "t.test" in spacing_sanitizer.sanitize(f'<img src="{url}">')[0]


@pytest.mark.parametrize("markup", ['<img src="">', '<video poster=""></video>', '<table background=""></table>'])
def test_empty_urls_stay_empty(spacing_sanitizer, markup):
    # A browser loads nothing for them, and would show data: as a broken image.
    assert markup in spacing_sanitizer.sanitize(markup)[0]


def test_select_becomes_one_line_per_option(spacing_sanitizer):
    clean, _, _ = spacing_sanitizer.sanitize(
        '<p id="text">Pick <select><option hidden selected>Choose</option><option>One</option>'
        '<option style="display:none">No</option><optgroup label="Group"><option label="Two" selected>2</option>'
        '<option label="&lt;b&gt;">3</option></optgroup></select> end</p>'
    )
    # The browser parses the result again, so the lines must be allowed in a paragraph.
    paragraph = html.fromstring(clean).get_element_by_id("text")
    lines = [line.text for line in paragraph.xpath(".//span[@style='display: block']")]
    assert lines == ["One", "Group", "\u2713 Two", "<b>"]
    assert paragraph.text_content() == "Pick OneGroup\u2713 Two<b> end"


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        ("<select><option disabled>One<option>Two<option>Three</select>", ["One", "\u2713 Two", "Three"]),
        ("<select><option selected>One<option selected>Two</select>", ["One", "\u2713 Two"]),
        ("<select multiple><option selected>One<option selected>Two</select>", ["\u2713 One", "\u2713 Two"]),
        ("<select size=2><option>One<option>Two</select>", ["One", "Two"]),
        ("<select><option selected disabled hidden>Choose<option>Two</select>", ["\u2713 Choose", "Two"]),
    ],
)
def test_check_mark_is_at_the_option_a_browser_selects(spacing_sanitizer, markup, expected):
    clean, _, _ = spacing_sanitizer.sanitize(markup)
    lines = html.fromstring(clean).xpath("//span[@style='display: block']")
    assert [line.text for line in lines] == expected


@pytest.mark.parametrize("attribute", ["hidden", 'style="display:none"', 'style="visibility:hidden"'])
def test_hidden_select_stays_hidden(spacing_sanitizer, attribute):
    clean, _, _ = spacing_sanitizer.sanitize(f"<p>Pick <select {attribute}><option>One</option></select>end</p>")
    assert "<p>Pick end</p>" in clean


def test_image_beside_a_reader_url_keeps_its_density(spacing_sanitizer):
    clean, _, _ = spacing_sanitizer.sanitize('<img srcset="x.png 2x, https://t.test/a.png 1x">')
    candidates = html.fromstring(clean).xpath("//img/@srcset")[0].split(", ")
    assert [candidate.split()[1] for candidate in candidates] == ["2x", "1x"]
    # A URL that ends in a comma would end its candidate and make "2x" a URL.
    assert not candidates[0].split()[0].endswith(",")


@pytest.mark.parametrize(
    "value",
    [
        r"u\72l(/settings)",
        r"url(\2fsettings)",
        "image-set(var(--a) 1x)",
        "image-set(url(https://t.test/x.png) 1x, var(--a) 2x)",
        "image-set(linear-gradient(image-set(var(--a) 1x), red) 1x",
        "image-set(var(--a) 1x",
        "url(/settings",
    ],
)
def test_css_that_hides_a_reader_url_loads_nothing(spacing_sanitizer, value):
    for markup in (
        f"<p style=\"--a:'/x';background:{value}\">Text</p>",
        f"<style>p {{background:{value}}}</style><p>Text</p>",
    ):
        clean, _, _ = spacing_sanitizer.sanitize(markup)
        assert "settings" not in clean
        assert "var(--a)" not in clean


@pytest.mark.parametrize(
    "value",
    [
        "image-set(linear-gradient(red, var(--c)) 1x, url(https://t.test/x.png) calc(1x + 1x))",
        "image-set(url(https://t.test/a) min(1x, 2x), url(https://t.test/b) max(2x, 3x))",
        "image-set(url(https://t.test/x.png) clamp(1x, 2x, 3x))",
        "-webkit-image-set(url(https://t.test/x.png) 1x) , conic-gradient(red, blue)",
        'image-set("https://t.test/x.png" type("image/png"))'.replace('"', "'"),
    ],
)
def test_image_sets_without_reader_urls_are_kept(spacing_sanitizer, value):
    clean, _, _ = spacing_sanitizer.sanitize(
        f'<style>p {{background:{value}}}</style><p style="background:{value}">T</p>'
    )
    assert clean.count(value) == 2


@pytest.mark.parametrize("url", ["https:fonts.googleapis.com/a", "https:/fonts.googleapis.com/a"])
@pytest.mark.parametrize(
    "markup",
    ['<link rel="stylesheet" href="{}">', "<style>@import '{}';</style>", "<style>@import url({});</style>"],
)
def test_path_that_looks_like_a_font_provider_is_dropped(spacing_sanitizer, markup, url):
    provider = "https://fonts.googleapis.com/a"
    assert provider in spacing_sanitizer.sanitize(markup.format(provider) + "Text")[0]
    assert "googleapis" not in spacing_sanitizer.sanitize(markup.format(url) + "Text")[0]


def test_paths_that_are_not_urls_are_kept(spacing_sanitizer):
    css = '[title="/keep"]::before { content: "/keep"; }'
    clean, _, _ = spacing_sanitizer.sanitize(f'<style>{css}</style><p title="/keep">/keep</p>')
    assert css in clean
    assert '<p title="/keep">/keep</p>' in clean


@pytest.mark.parametrize(
    "href",
    [
        "#part",
        "https://example.com/a?b=c",
        "HTTP://example.com",
        " https://example.com",
        "mailto:a@example.com",
        "tel:+1",
    ],
)
def test_links_with_their_own_destination_are_kept(spacing_sanitizer, href):
    clean, _, _ = spacing_sanitizer.sanitize(f'<a href="{href}">Link</a>')
    assert html.fromstring(clean).xpath("//a/@href") == [href.strip()]


@pytest.mark.parametrize(
    "href",
    [
        "",
        "?images=load",
        "/settings",
        "settings",
        "//example.com/a",
        "\\\\example.com",
        "http:?images=load",
        "https:/settings",
        "ht&#10;tp:?images=load",
        "&#1;/settings",
    ],
)
def test_links_that_resolve_against_the_reader_are_dropped(spacing_sanitizer, href):
    clean, _, _ = spacing_sanitizer.sanitize(f'<a href="{href}">Link</a><map name="m"><area href="{href}"></map>')
    page = html.fromstring(clean)
    assert page.xpath("//a/text()") == ["Link"]
    assert not page.xpath("//@href")


@pytest.mark.parametrize(
    ("parameter", "disposition"),
    [
        (b"filename*=utf-8''two%0Awords%09%00.txt", 'filename="two words  .txt"'),
        (b"filename*=utf-8''%0D%0A", "filename=attachment"),
        # A right-to-left override would show this name as "invoiceexe.jpg".
        (b"filename*=utf-8''invoice%E2%80%AEgpj.exe", 'filename="invoice gpj.exe"'),
        (b"filename*=utf-8''invoice%E2%81%A7gpj.exe", 'filename="invoice gpj.exe"'),
        # Direction marks around the dot would show this name as "report7.z".
        (b"filename*=utf-8''report%E2%80%8F.%E2%80%8F7z", 'filename="report . 7z"'),
        (b"filename*=utf-8''report%D8%9C.%D8%9C7z", 'filename="report . 7z"'),
        (b"filename*=utf-8''report%E2%80%8E.7z", 'filename="report .7z"'),
    ],
)
def test_control_characters_in_an_attachment_name_become_spaces(reader, parameter, disposition):
    raw = (
        b"From: a@example.com\r\nContent-Type: multipart/mixed; boundary=b\r\n\r\n--b\r\nContent-Type: text/plain\r\n\r\n"
        b"Text\r\n--b\r\nContent-Type: application/zip\r\nContent-Disposition: attachment; "
        + parameter
        + b"\r\n\r\ndata\r\n--b--\r\n"
    )
    client = reader(raw)
    page = html.fromstring(client.get("/email/m").get_data(as_text=True))
    links = {link for link in page.xpath("//a/@href") if link.startswith("/attachment/")}
    assert links
    for link in links:
        response = client.get(link)
        assert response.status_code == 200
        assert response.data == b"data"
        assert response.headers["Content-Disposition"] == f"attachment; {disposition}"


def test_other_sites_cannot_frame_the_reader(reader, browser_node, spacing_sanitizer):
    """A foreign page's frame stays empty while the reader's own message frame works."""
    response = reader(html_message(body=b"<p>Message text</p>"), sanitizer=spacing_sanitizer).get("/email/m")
    script = """
        const { chromium } = require(process.env.PLAYWRIGHT_NODE_MODULE || 'playwright');
        const assert = require('node:assert/strict');
        const input = __INPUT__;
        (async () => {
            const browser = await chromium.connect(process.env.OWNMAIL_BROWSER_WS_ENDPOINT);
            try {
                const page = await browser.newPage();
                await page.route('**/*', route => {
                    const url = new URL(route.request().url());
                    if (url.pathname === '/email/m') {
                        return route.fulfill({contentType: 'text/html', headers: input.headers, body: input.page});
                    }
                    if (url.pathname === '/framer') {
                        return route.fulfill({contentType: 'text/html', body: '<iframe src="http://reader.test/email/m"></iframe>'});
                    }
                    return route.fulfill({body: ''});
                });
                const framed = async origin => {
                    await page.goto(origin + '/framer');
                    await page.waitForTimeout(300);
                    const texts = await Promise.all(page.frames().slice(1).map(frame => frame.content()));
                    return texts.some(text => text.includes('Message text'));
                };
                assert.equal(await framed('http://other.test'), false);
                assert.equal(await framed('http://reader.test'), true);
                await page.goto('http://reader.test/email/m');
                assert.equal(await page.frameLocator('#ownmail-email-frame').locator('p').textContent(), 'Message text');
            } finally {
                await browser.close();
            }
        })().catch(error => { console.error(error); process.exit(1); });
    """.replace(
        "__INPUT__",
        json.dumps(
            {
                "page": response.get_data(as_text=True),
                "headers": {"Content-Security-Policy": response.headers["Content-Security-Policy"]},
            }
        ).replace("</", "<\\/"),
    )
    result = subprocess.run(
        [browser_node, "-e", script], cwd=SANITIZER_DIRECTORY, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
