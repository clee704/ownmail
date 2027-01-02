"""The sender's address beside the name, and direction controls in names and subjects."""

import pytest
from lxml import html

from tests import test_csrf_browser
from tests.conftest import PassthroughSanitizer, create_test_app
from tests.test_conversations import archive_of
from tests.test_csrf_browser import run_browser
from tests.test_live_sync import message

config = test_csrf_browser.config

# U+2069 also closes an isolate that the page opens around the name.
OVERRIDE = "\u2069\u202e"
LONG_ADDRESS = "a-long-mailbox-name-for-a-narrow-screen@mail.department.example.test"

# Lists each visible piece of text whose characters are not drawn from left to right.
REORDERED = r"""
const reordered = () => page.evaluate(() => {
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    const found = [];
    let seen = 0;
    for (let node; node = walker.nextNode();) {
        const boxes = [...node.data].map((character, i) => {
            const range = document.createRange();
            range.setStart(node, i);
            range.setEnd(node, i + 1);
            return character.trim() ? range.getBoundingClientRect() : null;
        }).filter(box => box && box.width);
        seen += boxes.length;
        if (boxes.some((box, i) => i && box.top < boxes[i - 1].bottom && box.top >= boxes[i - 1].top
            && box.left < boxes[i - 1].left)) found.push(node.data);
    }
    if (!seen) throw new Error('No visible text');
    return found;
});
"""


def archive_with(root, *senders, subject="Synthetic"):
    """One conversation with a message from each sender."""
    messages = []
    for i, sender in enumerate(senders, 1):
        headers = [
            f"Subject: {subject}",
            f"Message-ID: <m{i}@example.test>",
            f"From: {sender}",
            f"To: {sender}, reader@example.test",
            f"Date: 0{i} Jan 2024 12:00:00 +0000",
        ]
        if i > 1:
            headers.append("In-Reply-To: <m1@example.test>")
        messages.append(message(f"m{i}", state="eligible", raw=("\n".join(headers) + "\n\nBody text").encode()))
    return archive_of(root, messages)[0]


def id_from(archive, sender=""):
    (email_id,) = [row[0] for row in archive.search("") if sender in row[3]]
    return email_id


@pytest.mark.parametrize(
    ("sender", "byline"),
    [
        ('"ceo@bank.test" <mallory@example.test>', "ceo@bank.test mallory@example.test"),
        ("Dana <dana@example.test>", "Dana dana@example.test"),
        ("dana@example.test", "dana@example.test"),
        ('"Dana@example.test" <dana@example.test>', "Dana@example.test"),
        ("Dana", "Dana"),
    ],
)
def test_byline_shows_an_address_that_differs_from_the_name(tmp_path, sender, byline):
    archive = archive_with(tmp_path, sender)
    page = create_test_app(archive).test_client().get(f"/email/{id_from(archive)}").data
    (shown,) = html.fromstring(page).xpath('//span[@class="ownmail-reader-sender"]')
    assert " ".join(shown.text_content().split()) == byline


def test_direction_controls_do_not_reorder_other_text(browser_node, tmp_path, config):
    archive = archive_with(
        tmp_path,
        f"Bank{OVERRIDE} support <mallory@example.test>",
        "Dana <dana@example.test>",
        subject=f"Invoice{OVERRIDE} due",
    )
    run_browser(
        browser_node,
        archive,
        config,
        PassthroughSanitizer(),
        REORDERED
        + """
        for (const width of [1280, 375]) {
            await page.setViewportSize({width, height: 900});
            await page.goto(input.base + '/search');
            await page.locator('.ownmail-conversation-toggle').click();
            await page.locator('.ownmail-conversation-message').first().waitFor();
            assert.deepEqual(await reordered(), []);

            await page.goto(input.base + '/email/ID');
            assert.equal(await page.title(), 'Invoice due - ownmail');
            await page.locator('#ownmail-message-details-toggle').click();
            assert(await page.locator('#ownmail-message-metadata').isVisible());
            assert.deepEqual(await reordered(), []);

            await page.addInitScript(() => { window.print = () => {}; });
            await page.goto(input.base + '/print/ID');
            assert.equal(await page.locator('h1').textContent(), 'Invoice due');
            assert.deepEqual(await reordered(), []);
        }
        """.replace("ID", id_from(archive, "mallory")),
        conversations=True,
    )


def test_right_to_left_name_keeps_its_order_and_marks(browser_node, tmp_path, config):
    archive = archive_with(tmp_path, "דנה\u200f לוי <123@example.test>")
    run_browser(
        browser_node,
        archive,
        config,
        PassthroughSanitizer(),
        REORDERED
        + """
        await page.goto(input.base + '/email/ID');
        await page.locator('#ownmail-message-details-toggle').click();
        const name = 'דנה\\u200f לוי';
        // The name runs from right to left in the byline, From and To; the addresses do not.
        assert.deepEqual(await reordered(), [name, name, name]);
        const [nameBox, addressBox] = await Promise.all(
            ['a', '.ownmail-reader-address'].map(part => page.locator('.ownmail-reader-sender ' + part).boundingBox()));
        assert(nameBox.x + nameBox.width <= addressBox.x);
        """.replace("ID", id_from(archive)),
    )


def test_long_address_wraps_inside_a_narrow_screen(browser_node, tmp_path, config):
    archive = archive_with(tmp_path, f"Dana <{LONG_ADDRESS}>")
    run_browser(
        browser_node,
        archive,
        config,
        PassthroughSanitizer(),
        """
        await page.setViewportSize({width: 320, height: 700});
        await page.goto(input.base + '/email/ID');
        const address = page.locator('.ownmail-reader-address');
        assert.equal(await address.textContent(), 'ADDRESS');
        const box = await address.boundingBox();
        assert(box.x >= 0 && box.x + box.width <= 320, JSON.stringify(box));
        """.replace("ID", id_from(archive)).replace("ADDRESS", LONG_ADDRESS),
    )
