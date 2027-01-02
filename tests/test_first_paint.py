"""A page first appears in its final form: message laid out, sidebar as the user left it."""

import json
import subprocess

import pytest

from ownmail.archive import EmailArchive
from ownmail.web import create_app
from tests import test_email_contrast, test_reader_spacing
from tests.test_csrf_browser import serve

spacing_sanitizer = test_reader_spacing.spacing_sanitizer

# Each test holds back one script, so that a browser has time to paint what came before it.
SCRIPT = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const playwright = require(process.env.PLAYWRIGHT_NODE_MODULE || 'playwright');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
(async () => {
    const browser = await playwright[process.env.OWNMAIL_BROWSER_ENGINE || 'chromium'].connect(process.env.OWNMAIL_BROWSER_WS_ENDPOINT);
    try {
        const open = async (path, {script, delay = 0, width = 1280, theme = 'light', javaScriptEnabled = true, referer, prepare} = {}) => {
            const context = await browser.newContext({viewport: {width, height: 800}, javaScriptEnabled});
            const page = await context.newPage();
            page.on('pageerror', error => { throw error; });
            if (script) await page.route(url => url.pathname === '/static/' + script, async route => {
                await new Promise(resolve => setTimeout(resolve, delay));
                await route.continue();
            });
            await page.route('https://fixture.test/**', () => {});  // Never answers
            if (prepare) await page.addInitScript(prepare);
            await page.addInitScript(theme => {
                if (window !== top) return;
                localStorage.setItem('ownmail-sidebar', 'collapsed');
                localStorage.setItem('ownmail-theme', theme);
                window.seen = [];
                const look = () => {
                    const sidebar = document.getElementById('ownmail-sidebar');
                    const frame = document.getElementById('ownmail-email-frame');
                    const shown = document.body && getComputedStyle(document.body).visibility === 'visible';
                    if (shown && sidebar) seen.push({
                        sidebar: Math.round(sidebar.getBoundingClientRect().width),
                        message: !frame || getComputedStyle(frame).visibility === 'visible',
                        color: frame && frame.contentDocument.getElementById('ownmail-email-content')
                            && getComputedStyle(frame.contentDocument.getElementById('ownmail-email-content')).color
                    });
                    requestAnimationFrame(look);
                };
                look();
            }, theme);
            await page.goto(input.base + path, {waitUntil: 'commit', referer});
            return page;
        };
        const states = async page => {
            await page.waitForLoadState('load');
            await page.waitForFunction(() => seen.length > 2);
            return page.evaluate(() => seen);
        };
        __ASSERTIONS__
    } finally {
        await browser.close();
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


@pytest.fixture
def check(tmp_path, browser_node, spacing_sanitizer):
    archive = EmailArchive(tmp_path / "archive")
    for name, kind, text in (
        ("html", "text/html", "<p>Synthetic body</p>"),
        ("image", "text/html", '<p>Synthetic body</p><img src="https://fixture.test/image.png">'),
        ("plain", "text/plain", "Synthetic body"),
    ):
        raw = f"From: a@mail.example\nSubject: Synthetic {name}\nContent-Type: {kind}\n\n{text}\n"
        (archive.archive_dir / f"{name}.eml").write_text(raw)
        with archive.db._connect() as conn:
            conn.execute(
                "INSERT INTO emails (email_id, provider_id, filename, content_hash) VALUES (?, ?, ?, ?)",
                (name, name, f"{name}.eml", name),
            )

    def run(assertions):
        with serve(lambda hosts: create_app(archive, sanitizer=spacing_sanitizer, allowed_hosts=hosts)) as base:
            result = subprocess.run(
                [browser_node, "-e", SCRIPT.replace("__ASSERTIONS__", assertions)],
                input=json.dumps({"base": base}),
                cwd=test_email_contrast.SANITIZER_DIR,
                capture_output=True,
                text=True,
                timeout=60,
            )
        assert result.returncode == 0, result.stderr

    return run


@pytest.mark.parametrize("path", ["/search", "/email/html"])
def test_collapsed_sidebar_is_never_drawn_open(check, path):
    check(
        f"const path = {json.dumps(path)};"
        + """
        const page = await open(path, {script: 'app-shell.js', delay: 200});
        assert.deepEqual([...new Set((await states(page)).map(state => state.sidebar))], [56]);

        // A narrow window has a full-width menu, whatever the saved state.
        const narrow = await open(path, {width: 800});
        await states(narrow);
        if (path === '/search') {
            await narrow.locator('#ownmail-sidebar-toggle').click();
            assert(await narrow.locator('.ownmail-sidebar-label').first().isVisible());
        }
        """
    )


def test_reader_appears_together_with_its_message(check):
    check("""
        for (const script of ['email-fit.js', 'email-contrast.js', 'email-reader.js']) {
            for (const theme of ['light', 'dark']) {
                const page = await open('/email/html', {script, delay: 200, theme});
                const seen = await states(page);
                assert.deepEqual(seen.filter(state => !state.message), [], script);
                assert.equal(new Set(seen.map(state => state.color)).size, 1, script + ' in ' + theme);
            }
        }
    """)


def test_reader_does_not_wait_for_remote_images(check):
    check("""
        const withoutDeadline = () => {
            const real = window.setTimeout;
            window.setTimeout = (callback, delay, ...rest) => delay === 400 ? 0 : real(callback, delay, ...rest);
        };
        const page = await open('/email/image?images=load', {referer: input.base + '/', prepare: withoutDeadline});
        await page.getByRole('heading', {name: 'Synthetic image'}).waitFor({timeout: 5000});
        await page.frameLocator('#ownmail-email-frame').getByText('Synthetic body').waitFor({timeout: 5000});
        assert.deepEqual((await page.evaluate(() => seen)).filter(state => !state.message), []);
    """)


def test_slow_message_does_not_hold_the_page_back(check):
    check("""
        const page = await open('/email/html', {script: 'email-fit.js', delay: 3000});
        const started = Date.now();
        await page.getByRole('heading', {name: 'Synthetic html'}).waitFor({timeout: 2000});
        assert(Date.now() - started < 2000);
        assert.equal(await page.locator('#ownmail-email-frame[data-ready]').count(), 0);
        await page.frameLocator('#ownmail-email-frame').getByText('Synthetic body').waitFor({timeout: 10000});
    """)


def test_plain_text_message_and_page_without_scripts_are_not_held(check):
    check("""
        const plain = await open('/email/plain', {script: 'email-reader.js', delay: 3000});
        await plain.getByText('Synthetic body').waitFor({timeout: 2000});
        const bare = await open('/email/html', {javaScriptEnabled: false});
        await bare.getByRole('heading', {name: 'Synthetic html'}).waitFor({timeout: 2000});
    """)
