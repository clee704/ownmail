"""Sign in to the reader in Chromium with a disposable authenticator."""

import json
import os
import subprocess
from unittest.mock import MagicMock

import pytest

from ownmail.mcp_passkeys import PasskeyStore
from ownmail.web_sign_in import SignIn
from tests.conftest import create_test_app, mock_archive_db
from tests.test_email_contrast import SANITIZER_DIR
from tests.test_mcp_passkeys import HOST, ORIGIN

BROWSER_SCRIPT = r"""
const assert = require('node:assert/strict');
const playwright = require(process.env.PLAYWRIGHT_NODE_MODULE || 'playwright');
const lines = require('node:readline').createInterface({input: process.stdin})[Symbol.asyncIterator]();
const read = async () => JSON.parse((await lines.next()).value);
(async () => {
    const link = await read();
    const browser = await playwright.chromium.connect(process.env.OWNMAIL_BROWSER_WS_ENDPOINT);
    try {
        const context = await browser.newContext();
        let turn = Promise.resolve();
        const relay = async request => {
            const url = new URL(request.url());
            process.stdout.write(JSON.stringify({path: url.pathname + url.search, method: request.method(),
                headers: await request.allHeaders(), data: request.postData()}) + '\n');
            return read();
        };
        await context.route('**/*', async route => {
            const url = new URL(route.request().url());
            if (url.origin !== 'https://mail.example') return route.abort();
            assert.ok(!url.hash);
            // The pipe carries one request at a time.
            const reply = turn.then(() => relay(route.request()));
            turn = reply.catch(() => {});
            const response = await reply;
            const target = response.headers.Location;
            // Playwright would send a redirected request to the network, so the page repeats it instead.
            // That page is the test's own, so the reader's script policy does not apply to it.
            if (target) delete response.headers['Content-Security-Policy'];
            if (target) Object.assign(response, {status: 200, body: `<script>location.replace(${JSON.stringify(target)})</script>`});
            await route.fulfill(response);
        });
        const page = await context.newPage();
        const errors = [];
        page.on('pageerror', error => errors.push(error.message));
        const cdp = await context.newCDPSession(page);
        await cdp.send('WebAuthn.enable');
        await cdp.send('WebAuthn.addVirtualAuthenticator', {options: {
            protocol: 'ctap2', transport: 'internal', hasResidentKey: true,
            hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true
        }});
        const signIn = page.getByRole('button', {name: 'Sign in with passkey'});
        const create = page.getByRole('button', {name: 'Create passkey'});
        const expired = page.getByRole('status').filter({hasText: 'This page expired. Reload it and try again.'});

        await page.goto(link);
        assert.equal(page.url(), 'https://mail.example/passkey');
        // Reloading an expired page, as it says to do, keeps the link.
        await context.clearCookies();
        await create.click();
        await expired.waitFor();
        await page.reload();
        await create.waitFor();
        assert.equal(page.url(), 'https://mail.example/passkey');
        await create.click();
        // A new passkey leads to sign-in, which leads to the archive.
        await signIn.click();
        await page.waitForURL('https://mail.example/search');

        // A browser that was signed in before an upgrade has only the earlier cookie. Its first form works.
        await context.clearCookies({name: '__Host-ownmail_csrf'});
        await context.addCookies([{name: 'ownmail_csrf', value: 'A'.repeat(43), url: 'https://mail.example',
            httpOnly: true, secure: true, sameSite: 'Strict'}]);
        await page.goto('https://mail.example/settings');
        await page.getByRole('button', {name: 'Sign out'}).click();
        await page.waitForURL('https://mail.example/passkey');

        // A page opened while signed out returns after sign-in, even when the sign-in page is reloaded.
        await page.goto('https://mail.example/trash?from=a%26b');
        await signIn.waitFor();
        await page.reload();
        await signIn.click();
        await page.waitForURL('https://mail.example/trash?from=a%26b');

        await page.goto('https://mail.example/passkey');
        await context.clearCookies();
        await signIn.click();
        await expired.waitFor();
        await page.reload();
        await signIn.click();
        await page.waitForURL('https://mail.example/search');

        // A link opens in a tab that already shows the page.
        await page.goto('https://mail.example/passkey');
        await signIn.waitFor();
        await page.goto(link);
        await create.click();
        await page.getByRole('status').filter({hasText: 'This link is no longer valid.'}).waitFor();
        assert.deepEqual(errors, []);
    } finally {
        await browser.close();
    }
})().then(() => process.exit(0)).catch(error => { console.error(error.message); process.exit(1); });
setTimeout(() => process.exit(2), 30000);
"""


@pytest.mark.skipif(os.environ.get("OWNMAIL_BROWSER_ENGINE", "chromium") != "chromium", reason="Requires Chromium CDP")
def test_browser_creates_a_passkey_and_signs_in(browser_node, tmp_path):
    archive = MagicMock(archive_dir=tmp_path)
    archive.search.return_value = []
    archive.auto_expire_trash.return_value = 0
    archive.db = mock_archive_db(get_trashed_emails=[])
    store = PasskeyStore(tmp_path, {})
    link = store.issue(HOST, "Test device")
    client = create_test_app(archive, sign_in=SignIn(HOST, store)).test_client(use_cookies=False, csrf=False)
    # Relay browser requests over pipes so the HTTPS origin never leaves the test.
    with subprocess.Popen(
        [browser_node, "-e", BROWSER_SCRIPT],
        cwd=SANITIZER_DIR,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as node:
        print(json.dumps(link), file=node.stdin, flush=True)
        for line in node.stdout:
            request = json.loads(line)
            headers = {name: value for name, value in request.pop("headers").items() if not name.startswith(":")}
            response = client.open(**request, headers=headers, base_url=ORIGIN)
            names = dict.fromkeys(response.headers.keys())
            reply = {name: "\n".join(response.headers.getlist(name)) for name in names}
            print(
                json.dumps({"status": response.status_code, "headers": reply, "body": response.text}), file=node.stdin
            )
            node.stdin.flush()
        assert node.wait() == 0
