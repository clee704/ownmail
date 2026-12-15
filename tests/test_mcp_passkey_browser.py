"""Exercise the passkey page with a disposable Chromium authenticator."""

import json
import os
import subprocess

import pytest

from ownmail.mcp_passkeys import PasskeyStore
from tests import test_mcp_passkeys
from tests.test_email_contrast import SANITIZER_DIR

passkey_client = test_mcp_passkeys.passkey_client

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
        await context.route('**/*', async route => {
            const request = route.request();
            const url = new URL(request.url());
            if (url.origin !== 'https://mail.example' || !url.pathname.startsWith('/passkey')) return route.abort();
            assert.ok(!url.search && !url.hash);
            process.stdout.write(JSON.stringify({url: url.pathname, method: request.method(),
                headers: await request.allHeaders(), content: request.postData()}) + '\n');
            await route.fulfill(await read());
        });
        const page = await context.newPage();
        const cdp = await context.newCDPSession(page);
        await cdp.send('WebAuthn.enable');
        await cdp.send('WebAuthn.addVirtualAuthenticator', {options: {
            protocol: 'ctap2', transport: 'internal', hasResidentKey: true,
            hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true
        }});
        for (const [url, message] of [[link, 'Passkey created'], ['https://mail.example/passkey', 'Passkey verified']]) {
            await page.goto(url);
            assert.ok(page.url() === 'https://mail.example/passkey');
            await page.getByRole('button').click();
            await page.getByRole('status').filter({hasText: message}).waitFor();
        }
    } finally {
        await browser.close();
    }
})().then(() => process.exit(0)).catch(error => { console.error(error.name); process.exit(1); });
setTimeout(() => process.exit(2), 30000);
"""


@pytest.mark.skipif(os.environ.get("OWNMAIL_BROWSER_ENGINE", "chromium") != "chromium", reason="Requires Chromium CDP")
def test_browser_creates_and_uses_a_passkey(browser_node, passkey_client, tmp_path):
    store = PasskeyStore(tmp_path, {})
    # Relay browser requests to the ASGI app over pipes so the HTTPS origin never leaves the test.
    with subprocess.Popen(
        [browser_node, "-e", BROWSER_SCRIPT],
        cwd=SANITIZER_DIR,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as node:
        print(json.dumps(store.issue(test_mcp_passkeys.HOST, "Test device")), file=node.stdin, flush=True)
        passkey_client.headers.pop("origin")
        for line in node.stdout:
            passkey_client.cookies.clear()
            response = passkey_client.request(**json.loads(line))
            assert response.status_code == 200, response.url.path
            reply = {"headers": dict(response.headers), "body": response.text}
            print(json.dumps(reply), file=node.stdin, flush=True)
        assert node.wait() == 0
    assert store.list_keys()[0]["last_used"] is not None
