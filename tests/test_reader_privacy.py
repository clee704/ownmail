"""Response headers, sender verification, message links and attachment names."""

import json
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
        ("/search", 200, None),
        ("/", 302, None),
        ("/settings", 200, None),
        ("/raw/m", 200, None),
        ("/missing", 404, None),
        ("/static/style.css", 200, None),
        ("/email/m?images=load", 200, MESSAGE_CSP),
        ("/email/m?images=block", 200, IMAGE_BLOCKING_CSP),
        ("/print/m?images=load", 200, MESSAGE_CSP),
    ],
)
def test_responses_refuse_foreign_frames_and_referrers(reader, path, status, policy):
    response = reader(html_message()).get(path)
    assert response.status_code == status
    expected = f"{policy}; {FRAME_CSP}" if policy else FRAME_CSP
    assert response.headers.getlist("Content-Security-Policy") == [expected]
    assert response.headers["Referrer-Policy"] == "same-origin"


def test_rejected_requests_refuse_foreign_frames(reader):
    client = reader(html_message())
    rejected_host = client.get("/search", headers={"Host": "other.test"})
    rejected_post = client.post("/settings", headers={"Origin": "https://other.test"})
    assert (rejected_host.status_code, rejected_post.status_code) == (400, 403)
    for response in (rejected_host, rejected_post):
        assert response.headers["Content-Security-Policy"] == FRAME_CSP


def test_inline_attachment_keeps_its_sandbox(reader):
    raw = b'Content-Type: application/pdf\r\nContent-Disposition: attachment; filename="a.pdf"\r\n\r\n%PDF'
    response = reader(raw).get("/attachment/m/0")
    assert response.headers["Content-Security-Policy"] == f"{ATTACHMENT_CSP}; {FRAME_CSP}"


def results(value):
    return b"Authentication-Results: " + value + b"\r\n"


@pytest.mark.parametrize(
    ("headers", "blocked"),
    [
        (b"", False),
        (results(b"mx.example.net; spf=fail smtp.mailfrom=x.test"), False),
        (results(b"mx.example.net; dkim=pass; dmarc=pass header.from=example.com"), False),
        (results(b"mx.example.net; spf=pass;\r\n dmarc=fail (p=NONE) header.from=example.com"), True),
        (results(b"spf=pass smtp.mailfrom=x.test;DMARC=Fail action=none"), True),
        # The sender can write any header below the receiving server's.
        (results(b"mx.example.net; dmarc=fail") + results(b"mx.example.net; dmarc=pass"), True),
        (results(b"mx.example.net; dmarc=pass") + results(b"mx.example.net; dmarc=fail"), False),
    ],
)
def test_trusted_sender_that_failed_dmarc_does_not_load_images(reader, headers, blocked):
    client = reader(html_message(headers), block_images=True, trusted_senders=["sender@example.com"])
    for path in ("/email/m", "/print/m"):
        policy = client.get(path).headers["Content-Security-Policy"]
        assert policy.startswith(IMAGE_BLOCKING_CSP if blocked else MESSAGE_CSP)
    page = client.get("/email/m").get_data(as_text=True)
    assert ("address may be forged" in page) == blocked
    loaded = client.get("/email/m?images=load")
    assert loaded.headers["Content-Security-Policy"].startswith(MESSAGE_CSP)


def test_failed_dmarc_blocks_nothing_when_blocking_is_off(reader):
    client = reader(html_message(results(b"mx.example.net; dmarc=fail")), block_images=False)
    assert client.get("/email/m").headers["Content-Security-Policy"].startswith(MESSAGE_CSP)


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
    ],
)
def test_attachment_with_control_characters_in_its_name_downloads(reader, parameter, disposition):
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
