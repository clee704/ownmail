"""An open message list follows downloads in a real browser, over a real archive."""

import subprocess
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest

from ownmail import downloads
from ownmail.archive import EmailArchive
from tests.conftest import PassthroughSanitizer
from tests.test_conversation_lists import HELPERS as ROWS
from tests.test_conversations import archive_of, mail
from tests.test_csrf_browser import run_browser
from tests.test_downloads import CONFIG, Clock, Helper, make_process
from tests.test_live_sync import sync

HELPERS = (
    ROWS
    + """
        // Longer than the three seconds between the page's own requests.
        context.setDefaultTimeout(6000);
        await page.setViewportSize({width: 1000, height: 400});
        const notice = page.locator('#ownmail-list-notice');
        const subjects = () => page.locator('#ownmail-email-list > li').evaluateAll(
            all => all.map(li => li.querySelector('.ownmail-email-subject').textContent.trim()));
        const single = subject => page.locator('#ownmail-email-list > li.ownmail-email-row', {hasText: subject});
        const link = item => item.locator('a.ownmail-email-row-link');
        const top = locator => locator.evaluate(element => element.getBoundingClientRect().top);
        // Switching to the window makes the page ask for the state at once instead of on its next poll.
        const comeBack = async () => {
            const answer = page.waitForResponse(response => response.url().endsWith('/downloads/check'));
            await page.evaluate(() => window.dispatchEvent(new Event('focus')));
            await answer;
        };
        const appears = locator => locator.waitFor();
        const leaves = locator => locator.waitFor({state: 'detached'});
        const openList = async (path = '/search') => {
            await page.goto(input.base + path);
            await page.evaluate(() => { window.sameDocument = true; });
            // Chromium would keep the reading position by itself, unlike Safari.
            await page.addStyleTag({content: 'html { overflow-anchor: none !important; }'});
        };
"""
)


class Mailbox:
    """An archive whose downloads the test starts, fills and ends."""

    def __init__(self, root, messages, monkeypatch):
        self.archive, self.server = archive_of(root, messages)
        self.config = root / "config.yaml"
        self.clock = Clock()
        self.starts = 0
        self.process = None
        self.set_interval(5)
        monkeypatch.setattr(downloads, "datetime", self.clock)
        monkeypatch.setattr(
            downloads,
            "subprocess",
            SimpleNamespace(Popen=self._start, DEVNULL=subprocess.DEVNULL, TimeoutExpired=subprocess.TimeoutExpired),
        )

    def _start(self, *args, **kwargs):
        self.starts += 1
        self.command = args[0]
        self.process = make_process()
        return self.process

    def set_interval(self, minutes):
        self.config.write_text(f"web:\n  download_interval_minutes: {minutes}\n")

    def finish(self, *messages, returncode=0):
        """End the download after it stored these messages, writing as the separate process it is."""
        self.server.messages.update({message.message_id: message for message in messages})
        archive = EmailArchive(self.archive.archive_dir, self.archive.config)
        sync(archive, self.server)
        archive.refresh_threads()
        self.process.returncode = returncode

    def trash(self, name):
        with self.archive.db._connect() as conn:
            rows = conn.execute("SELECT email_id FROM emails WHERE subject = ?", (name,)).fetchall()
        assert len(rows) == 1
        assert self.archive.trash_email(rows[0][0])

    def later(self):
        self.clock.current += timedelta(minutes=2)

    def browse(self, node, assertions, **steps):
        run_browser(
            node,
            self.archive,
            self.config,
            PassthroughSanitizer(),
            HELPERS + assertions + "assert(await page.evaluate(() => window.sameDocument));",
            conversations=True,
            steps={"later": self.later, **steps},
        )


@pytest.fixture
def mailbox(tmp_path, monkeypatch):
    return lambda *messages: Mailbox(tmp_path, messages, monkeypatch)


def filler(count, month="Mar", year=2024):
    return [mail(f"{month}{n}", "dee", f"{month} {n:02}", f"{n:02} {month} {year}") for n in range(1, count + 1)]


def test_opening_a_list_starts_one_download_and_shows_what_it_brings(browser_node, mailbox):
    box = mailbox(mail("solo", "dee", "Lunch", "02 Jan 2024"))
    box.browse(
        browser_node,
        """
        await openList();
        assert.deepEqual(await subjects(), ['Lunch']);
        // A second tab joins the download that the first one started.
        const other = await context.newPage();
        await other.goto(input.base + '/search?q=lunch');
        assert.deepEqual(await requests(), [['POST', '/downloads/check', 200], ['POST', '/downloads/check', 200]]);

        await step('finish');
        await appears(single('Dinner'));
        assert.deepEqual(await subjects(), ['Dinner after lunch', 'Lunch']);
        await other.locator('.ownmail-toolbar-range', {hasText: '1–2 conversations'}).waitFor();
        assert.equal(await notice.isVisible(), false);

        // The new row works like the ones that came with the page.
        await single('Dinner').locator('input').check();
        assert.equal(await bar(), '1 message selected');
        await navigate(() => link(single('Dinner')).click());
        assert(page.url().includes('/email/'));
        await page.goBack();
        await page.evaluate(() => { window.sameDocument = true; });
        """,
        finish=lambda: box.finish(mail("dinner", "ana", "Dinner after lunch", "03 Jan 2024")),
    )
    assert box.starts == 1


def test_returning_to_a_list_checks_again_after_a_minute(browser_node, mailbox):
    box = mailbox(mail("solo", "dee", "Lunch", "02 Jan 2024"))
    box.browse(
        browser_node,
        """
        const setHidden = hidden => page.evaluate(hidden => {
            Object.defineProperty(document, 'hidden', {value: hidden, configurable: true});
            document.dispatchEvent(new Event('visibilitychange'));
        }, hidden);
        await openList();
        await step('finish');
        await comeBack();
        await appears(single('Dinner'));
        await setHidden(true);
        await step('later');
        assert.equal((await requests()).length, 2);
        await setHidden(false);
        assert.deepEqual(await requests(), [['POST', '/downloads/check', 200]]);

        // The Back button can restore the page from memory.
        await step('finish');
        await comeBack();
        await step('later');
        await requests();
        await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true})));
        assert.deepEqual(await requests(), [['POST', '/downloads/check', 200]]);
        """,
        finish=lambda: box.finish(mail("dinner", "ana", "Dinner", "03 Jan 2024")),
    )
    assert box.starts == 3


def test_no_download_starts_while_the_schedule_is_off(browser_node, mailbox):
    box = mailbox(mail("solo", "dee", "Lunch", "02 Jan 2024"))
    box.set_interval(0)
    box.browse(
        browser_node,
        """
        await openList();
        await comeBack();
        assert.deepEqual((await requests()).map(entry => entry[2]), [200, 200]);
        assert.deepEqual(await subjects(), ['Lunch']);
        assert.equal(await notice.isVisible(), false);
        """,
    )
    assert box.starts == 0


def test_an_open_list_shows_mail_that_a_quick_check_found(browser_node, mailbox, monkeypatch):
    box = mailbox(mail("solo", "dee", "Lunch", "02 Jan 2024"))
    box.config.write_text(box.config.read_text() + CONFIG)
    helpers = []
    monkeypatch.setattr(Helper, "started", helpers)
    monkeypatch.setattr(downloads.inbox_checks, "InboxHelper", Helper)

    def wait_for(happened):
        deadline = time.monotonic() + 5
        while not happened():
            assert time.monotonic() < deadline
            time.sleep(0.02)

    def answer(count, *changed):
        wait_for(lambda: helpers and helpers[0].asked == count)
        helpers[0].answer(*changed)
        wait_for(lambda: box.starts == count)

    def first():
        answer(1, "work", "home")
        box.finish()

    def arrives():
        box.clock.current += timedelta(seconds=30)
        answer(2, "work")

    box.browse(
        browser_node,
        """
        const poll = async seconds => {
            const answer = page.waitForResponse(response => response.url().endsWith('/downloads/watch'));
            await page.clock.fastForward(seconds * 1000);
            return (await answer).json();
        };
        await page.clock.install();
        await openList();
        await step('first');
        assert.equal((await poll(3)).state, 'succeeded');
        await step('arrives');
        assert((await poll(15)).running);
        await step('finish');
        await poll(3);
        await appears(single('Dinner'));
        // The page asked for no download by itself.
        assert.deepEqual(await requests(), [['POST', '/downloads/check', 200]]);
        """,
        first=first,
        arrives=arrives,
        finish=lambda: box.finish(mail("dinner", "ana", "Dinner", "03 Jan 2024")),
    )
    assert box.starts == 2
    assert box.command[-1] == "--source=work"


def test_an_update_leaves_the_reader_where_they_are(browser_node, mailbox):
    box = mailbox(*filler(12), *filler(5, "Feb"))

    def finish():
        for subject in ("Mar 10", "Mar 06"):
            box.trash(subject)
        box.finish(
            mail("reply8", "ben", "Re: Mar 08", "01 Apr 2024", parent="Mar8"),
            mail("reply9", "ben", "Re: Mar 09", "02 Apr 2024", parent="Mar9"),
            *filler(3, "May"),
        )

    box.browse(
        browser_node,
        """
        await openList();
        await page.locator('#search-input').fill('unsent words');
        for (const subject of ['Mar 09', 'Mar 06']) await single(subject).locator('input').check();
        await single('Mar 12').locator('input').check();
        const reading = single('Mar 03');
        await link(reading).focus();
        await reading.evaluate(row => window.scrollBy(0, row.getBoundingClientRect().top - 150));
        const before = await top(reading);
        assert(Math.abs(before - 150) < 1);

        await step('finish');
        await comeBack();
        await appears(row('Mar 08'));
        // A row that is selected stays as it was, whether its message was trashed or answered.
        assert.deepEqual((await subjects()).slice(0, 10), ['May 03', 'May 02', 'May 01', 'Re: Mar 08',
            'Mar 12', 'Mar 11', 'Mar 09', 'Mar 07', 'Mar 06', 'Mar 05']);
        assert(Math.abs(await top(reading) - before) < 1);
        assert(await link(reading).evaluate(a => a === document.activeElement));
        assert.equal(await page.locator('#search-input').inputValue(), 'unsent words');
        assert.equal(await bar(), '3 messages selected');

        await page.getByRole('button', {name: 'Clear selection'}).click();
        await comeBack();
        await leaves(single('Mar 06'));
        assert.deepEqual((await subjects()).slice(3, 6), ['Re: Mar 09', 'Re: Mar 08', 'Mar 12']);
        """,
        finish=finish,
    )


def test_an_update_keeps_an_open_conversation_open(browser_node, mailbox):
    box = mailbox(
        *filler(9),
        mail("harbor1", "ana", "Harbor plan", "01 Jan 2024"),
        mail("harbor2", "ben", "Re: Harbor plan", "02 Jan 2024", parent="harbor1"),
        *filler(8, "Dec", 2023),
    )
    box.browse(
        browser_node,
        """
        await openList();
        await open('Harbor');
        const reading = messages('Harbor').nth(1);
        await link(reading).focus();
        await reading.evaluate(row => window.scrollBy(0, row.getBoundingClientRect().top - 150));
        const before = await top(reading);

        await step('finish');
        await comeBack();
        await appears(messages('Harbor').nth(2));
        assert.deepEqual((await subjects()).slice(0, 2), ['Re: Harbor plan', 'Mar 09']);
        assert.equal(await toggle('Harbor').getAttribute('aria-expanded'), 'true');
        assert(Math.abs(await top(reading) - before) < 1);
        assert(await link(reading).evaluate(a => a === document.activeElement));
        """,
        finish=lambda: box.finish(mail("harbor3", "ana", "Re: Harbor plan", "01 Apr 2024", parent="harbor2")),
    )


def test_an_empty_list_fills_and_empties_with_the_inbox(browser_node, mailbox):
    box = mailbox(mail("solo", "dee", "Lunch", "02 Jan 2024"))
    active = mail("inbox", "ana", "Harbor plan", "03 Jan 2024", state="active", labels=["INBOX"])
    box.browse(
        browser_node,
        """
        const empty = page.locator('.ownmail-no-results');
        const badge = page.locator('nav [aria-label="Active"] .ownmail-sidebar-badge');
        await openList('/search?q=is%3Aactive');
        assert(await empty.isVisible());
        assert.equal(await page.locator('#ownmail-select-all').isVisible(), false);
        await step('arrive');
        await comeBack();
        await appears(single('Harbor plan'));
        assert.equal(await empty.count(), 0);
        assert(await page.locator('#ownmail-select-all').isVisible());
        assert.equal(await badge.textContent(), '1');

        await step('later');
        await comeBack();
        await step('remove');
        await comeBack();
        await leaves(single('Harbor plan'));
        assert(await empty.isVisible());
        assert.equal(await badge.textContent(), '0');
        """,
        arrive=lambda: box.finish(active),
        remove=lambda: box.finish(mail("inbox", "ana", "Harbor plan", "03 Jan 2024", state="discarded")),
    )


def test_failures_keep_the_list_and_say_so_until_it_works_again(browser_node, mailbox):
    box = mailbox(*filler(20))
    box.browse(
        browser_node,
        """
        const says = text => notice.filter({hasText: text}).waitFor();
        const gone = () => notice.waitFor({state: 'hidden'});
        await openList();
        await page.evaluate(() => window.scrollTo(0, 300));
        const before = await top(single('Mar 20'));
        await step('fail');
        await comeBack();
        await says('Could not refresh all mail. The downloader stopped before it finished.');
        assert(Math.abs(await top(single('Mar 20')) - before) < 1);
        assert.equal((await subjects()).length, 20);

        // A running download has not fixed anything yet.
        await step('later');
        await comeBack();
        await says('Could not refresh all mail.');
        await step('finish');
        await comeBack();
        await gone();

        let status = 0;
        await page.route('**/downloads/*', route => status ?
            route.fulfill({status, contentType: 'application/json', body: '{"error": "refused"}'}) : route.abort());
        await page.evaluate(() => window.dispatchEvent(new Event('focus')));
        await page.waitForTimeout(200);
        assert.equal(await notice.isVisible(), false);
        await page.evaluate(() => window.dispatchEvent(new Event('focus')));
        await says('Could not refresh this list. Check the server connection.');
        status = 401;
        await page.evaluate(() => window.dispatchEvent(new Event('focus')));
        await says('Could not refresh this list. You are signed out. Reload the page to sign in.');
        assert.equal((await subjects()).length, 20);
        await page.unroute('**/downloads/*');
        await comeBack();
        await gone();
        """,
        fail=lambda: box.finish(returncode=1),
        finish=box.finish,
    )
