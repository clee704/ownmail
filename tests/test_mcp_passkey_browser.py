"""Exercise the passkey and approval pages with a disposable Chromium authenticator."""

import json
import os
import subprocess
from urllib.parse import parse_qs, urlsplit

import pytest

from ownmail.mcp_passkeys import PasskeyStore
from tests import test_mcp_oauth, test_mcp_passkeys
from tests.test_email_contrast import SANITIZER_DIR

public_server = test_mcp_oauth.public_server
public_client = test_mcp_oauth.public_client

BROWSER_SCRIPT = r"""
const assert = require('node:assert/strict');
const playwright = require(process.env.PLAYWRIGHT_NODE_MODULE || 'playwright');
const lines = require('node:readline').createInterface({input: process.stdin})[Symbol.asyncIterator]();
const read = async () => JSON.parse((await lines.next()).value);
(async () => {
    const [link, approval] = await read();
    const browser = await playwright.chromium.connect(process.env.OWNMAIL_BROWSER_WS_ENDPOINT);
    try {
        const context = await browser.newContext();
        await context.route('**/*', async route => {
            const request = route.request();
            const url = new URL(request.url());
            if (url.origin === 'https://client.example') return route.fulfill({body: 'connected'});
            if (url.origin !== 'https://mail.example') return route.abort();
            assert.ok(!url.hash);
            assert.ok(/^(\?link=[0-9a-f]{8})?$/.test(url.search) || url.pathname === '/passkey/approve');
            process.stdout.write(JSON.stringify({url: url.pathname + url.search, method: request.method(),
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
        await page.goto(approval);
        await page.getByRole('heading', {name: 'Let client.example read your mail?'}).waitFor();
        const text = await page.locator('#site').textContent();
        assert.ok(text.startsWith('An app asks to search and read every message in the archive at mail.example.'));
        // Reloading keeps the request, and approving hands the code to the client.
        await page.reload();
        assert.ok(/^ownmail mcp approve [A-Z2-7]{4}-[A-Z2-7]{4}-[A-Z2-7]{4}$/.test(await page.locator('code').innerText()));
        await page.getByRole('button', {name: 'Approve with passkey'}).click();
        await page.getByRole('status').filter({hasText: 'This code is not confirmed'}).waitFor();
        // The test ran the command after that answer, so the same page can go on.
        await page.getByRole('button', {name: 'Approve with passkey'}).click();
        await page.waitForURL(url => url.origin === 'https://client.example');
        const query = new URL(page.url()).searchParams;
        assert.ok(query.get('state') === 'client-state' && query.get('code').length === 43);
    } finally {
        await browser.close();
    }
})().then(() => process.exit(0)).catch(error => { console.error(error.name); process.exit(1); });
setTimeout(() => process.exit(2), 30000);
"""


@pytest.mark.skipif(os.environ.get("OWNMAIL_BROWSER_ENGINE", "chromium") != "chromium", reason="Requires Chromium CDP")
def test_browser_creates_a_passkey_and_approves_a_client(browser_node, public_client, tmp_path):
    store = PasskeyStore(tmp_path, {})
    link = store.issue(test_mcp_passkeys.HOST, "Test device")
    client_id = test_mcp_oauth.register(public_client).json()["client_id"]
    approval = test_mcp_oauth.ask(public_client, client_id)
    # Relay browser requests to the ASGI app over pipes so the HTTPS origin never leaves the test.
    with subprocess.Popen(
        [browser_node, "-e", BROWSER_SCRIPT],
        cwd=SANITIZER_DIR,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as node:
        print(json.dumps([link, approval]), file=node.stdin, flush=True)
        public_client.headers.pop("origin")
        unconfirmed = 0
        for line in node.stdout:
            public_client.cookies.clear()
            response = public_client.request(**json.loads(line))
            if response.status_code == 409:
                unconfirmed += 1
                test_mcp_oauth.confirm(public_client, parse_qs(urlsplit(approval).query)["request"][0])
            else:
                assert response.status_code == 200, response.url.path
            reply = {"status": response.status_code, "headers": dict(response.headers), "body": response.text}
            print(json.dumps(reply), file=node.stdin, flush=True)
        assert node.wait() == 0
    assert unconfirmed == 1
    assert store.list_keys()[0]["last_used"] is not None
