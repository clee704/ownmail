"""Without sign-in, another site's page can open the reader but load nothing from it."""

import base64
import json
import subprocess
import threading
from contextlib import contextmanager
from email.message import EmailMessage

import pytest
from flask import request
from werkzeug.serving import make_server

from ownmail.web import create_app
from tests import test_csrf_browser, test_email_contrast, test_reader_spacing
from tests.conftest import create_test_app
from tests.test_csrf_browser import BROWSER_SCRIPT, serve

spacing_sanitizer = test_reader_spacing.spacing_sanitizer
archive = test_csrf_browser.archive

PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
PDF = b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[]/Count 0>>endobj\ntrailer<</Root 1 0 R>>\n"
PATHS = ["/search?q=guess", "/email/msg1", "/csrf-token", "/static/style.css", "/manifest.webmanifest"]


def fetch_metadata(site, mode, destination):
    return {"Sec-Fetch-Site": site, "Sec-Fetch-Mode": mode, "Sec-Fetch-Dest": destination}


@pytest.fixture
def client(archive):
    return create_test_app(archive).test_client()


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(
    ("mode", "destination"),
    [("no-cors", "image"), ("no-cors", "script"), ("cors", "empty"), ("navigate", "iframe"), ("navigate", "object")],
)
def test_other_sites_load_nothing(client, archive, path, mode, destination):
    response = client.get(path, headers=fetch_metadata("cross-site", mode, destination))
    assert response.status_code == 403
    assert response.text == "Request rejected: it came from another site.\n"
    archive.search.assert_not_called()


@pytest.mark.parametrize(
    "headers",
    [
        fetch_metadata("cross-site", "navigate", "document"),  # A link on another site
        fetch_metadata("none", "navigate", "document"),  # The address bar or the Home Screen
        fetch_metadata("same-origin", "no-cors", "image"),
        {},  # A script, or a browser on plain HTTP
    ],
)
@pytest.mark.parametrize("path", PATHS)
def test_other_requests_pass(client, path, headers):
    assert client.get(path, headers=headers).status_code == 200


@contextmanager
def serve_page(app):
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()


def test_reader_and_its_sandboxed_frames_work_in_a_browser(browser_node, spacing_sanitizer, archive, tmp_path):
    """Everything the reader asks for passes, and the same requests from another site fail."""
    message = EmailMessage()
    message["Subject"] = "Synthetic message"
    message["From"] = "Sender <sender@mail.example>"
    message.set_content('<p>Synthetic newsletter</p><img id="inline" src="cid:pixel" alt="">', subtype="html")
    message.add_related(PIXEL, "image", "png", cid="<pixel>")
    message.add_attachment(PIXEL, maintype="image", subtype="png", filename="pixel.png")
    message.add_attachment(PDF, maintype="application", subtype="pdf", filename="page.pdf")
    (tmp_path / "msg1.eml").write_bytes(message.as_bytes())
    log = []

    def build(hosts):
        app = create_app(archive, sanitizer=spacing_sanitizer, allowed_hosts=hosts, conversations=False)

        @app.after_request
        def record(response):
            log.append((request.path, response.status_code))
            return response

        return app

    assertions = """
        const open = async click => {
            const [popup] = await Promise.all([context.waitForEvent('page'), click()]);
            await popup.waitForLoadState('load');
            return popup;
        };
        await page.goto(input.base + '/email/msg1');
        const style = () => message().locator('#inline').evaluate(image => [
            image.naturalWidth, [...image.ownerDocument.styleSheets].some(sheet => sheet.cssRules.length)]);
        assert.deepEqual(await style(), [1, true], 'The sandboxed frame loads its image and stylesheet');

        const image = await open(() => page.locator('.ownmail-attachment-name', {hasText: 'pixel.png'}).click());
        assert.deepEqual(await image.evaluate(() => [self.origin, document.images[0].naturalWidth]), ['null', 1]);
        await image.reload();
        assert.equal(await image.evaluate(() => document.images[0].naturalWidth), 1);
        for (const name of ['pixel.png', 'page.pdf']) {
            const [download] = await Promise.all([
                page.waitForEvent('download'), page.getByRole('link', {name: 'Download ' + name}).click()]);
            assert.equal(await download.failure(), null);
        }
        await page.evaluate(() => { window.print = () => {}; });
        const print = await open(async () => {
            await openMenu();
            await page.locator('#ownmail-print-message').click();
        });
        assert.ok(await print.locator('#ownmail-pdf-body').isVisible());
        assert.equal(await page.evaluate(async () => (await fetch('/manifest.webmanifest')).status), 200);

        // localhost and 127.0.0.1 are different sites.
        await context.route(input.foreign, route => route.continue());
        await page.goto(input.foreign);
        await page.evaluate(base => fetch(base + '/foreign-fetch', {mode: 'no-cors'}), input.base);
        await page.getByRole('link').click();
        await page.locator('#ownmail-email-frame').waitFor();
        await page.waitForLoadState('load');
        assert.deepEqual(await style(), [1, true], 'A link from another site opens the whole message');
    """

    def foreign_page(environ, start_response):
        start_response("200 OK", [("Content-Type", "text/html")])
        return [
            f"""<script src="{base}/foreign-script"></script><img src="{base}/foreign-image">
            <iframe src="{base}/foreign-frame"></iframe><a href="{base}/email/msg1?from=foreign">Message</a>""".encode()
        ]

    with serve(build) as base, serve_page(foreign_page) as foreign_base:
        script = BROWSER_SCRIPT.replace("__MESSAGE_HELPERS__", test_email_contrast.MESSAGE_HELPERS)
        result = subprocess.run(
            [browser_node, "-e", script.replace("__ASSERTIONS__", assertions)],
            input=json.dumps({"base": base, "foreign": foreign_base.replace("127.0.0.1", "localhost") + "/"}),
            cwd=test_email_contrast.SANITIZER_DIR,
            capture_output=True,
            text=True,
            timeout=90,
        )
    assert result.returncode == 0, result.stderr
    refused = ["/foreign-fetch", "/foreign-frame", "/foreign-image", "/foreign-script"]
    assert sorted(path for path, status in log if status == 403) == refused
