"""Conversation rows, their selection scope and both trash actions, through real routes."""

import pytest
from lxml import html

from ownmail.yaml_util import load_yaml
from tests import test_conversations
from tests.conftest import PassthroughSanitizer, create_test_app
from tests.test_conversations import HARBOR, archive_of, mail, names
from tests.test_csrf_browser import run_browser

archived = test_conversations.archived
mixed = test_conversations.mixed


def client_of(archive, **options):
    return create_test_app(archive, **{"conversations": True, "display_timezone": "UTC", **options}).test_client()


def rows_of(client, path="/search"):
    response = client.get(path)
    assert response.status_code == 200
    return html.fromstring(response.data).xpath('//ul[@id="ownmail-email-list"]/li')


def text(node, css_class):
    found = node.xpath(f'.//*[contains(concat(" ", @class, " "), " {css_class} ")]')
    return " ".join(found[0].text_content().split()) if found else None


def in_trash(archive):
    return set(names(archive, [row[0] for row in archive.db.get_trashed_emails()]).values())


def expand(client, row):
    response = client.get(row.get("data-url"))
    assert response.status_code == 200
    return html.fromstring(response.data)


def test_row_summarizes_the_conversation_by_its_newest_match(archived):
    row = rows_of(client_of(archived), "/search?q=budget")[1]
    assert text(row, "ownmail-conversation-participants") == "Ana Reyes, Ben Okafor"
    assert text(row, "ownmail-conversation-count") == "1 of 3"
    assert text(row, "ownmail-email-subject") == "Re: Harbor plan"
    assert text(row, "ownmail-email-snippet") == "budget harbor2"
    assert text(row, "ownmail-email-date") == "Jan 03, 2024"


def test_a_single_message_keeps_the_row_it_has_in_the_message_list(archived):
    grouped = {text(row, "ownmail-email-subject"): row for row in rows_of(client_of(archived))}
    flat = {text(row, "ownmail-email-subject"): row for row in rows_of(client_of(archived, conversations=False))}
    for subject in ("Lunch", "Newsletter"):
        markup = [html.tostring(rows[subject], encoding="unicode").split() for rows in (grouped, flat)]
        assert markup[0] == markup[1]


def label_of(tree, node):
    """Return the name that screen readers give the node."""
    return " ".join(
        " ".join(tree.get_element_by_id(i).text_content().split()) for i in node.get("aria-labelledby").split()
    )


def test_row_names_its_controls_and_state(archived):
    tree = html.fromstring(client_of(archived).get("/search?q=budget").data)
    toggle = tree.xpath('//button[contains(@class, "ownmail-conversation-toggle")]')[1]
    assert label_of(tree, toggle) == "Ana Reyes, Ben Okafor 1 of 3 messages match Re: Harbor plan Jan 03, 2024"
    assert toggle.get("aria-expanded") == "false"
    panel = tree.get_element_by_id(toggle.get("aria-controls"))
    assert "hidden" in panel.attrib
    assert panel.get("aria-label") == "Messages in Re: Harbor plan"
    checkbox = toggle.xpath('ancestor::li//input[@type="checkbox"]')[0]
    assert checkbox.get("aria-label") == "Select 1 matching message in Re: Harbor plan"


def test_pages_count_conversations_and_state_the_total(archived):
    client = client_of(archived, page_size=3)
    pages = [html.fromstring(client.get(f"/search?page={page}").data) for page in (1, 2)]
    assert [len(page.xpath('//ul[@id="ownmail-email-list"]/li')) for page in pages] == [3, 1]
    assert [text(page, "ownmail-toolbar-range") for page in pages] == [
        "1–3 of 4 conversations",
        "4–4 of 4 conversations",
    ]


def test_expanded_messages_mark_the_matching_ones_and_return_to_the_list(archived):
    client = client_of(archived)
    path = "/search?q=label%3AWork&sort=date_asc"
    messages = expand(client, rows_of(client, path)[0]).xpath('//li[contains(@class, "ownmail-conversation-message")]')
    assert [text(m, "ownmail-email-snippet").split()[-1] for m in messages] == HARBOR
    assert [text(m, "ownmail-match-tag") for m in messages] == ["Match", None, None]
    link = messages[1].xpath('.//a[contains(@class, "ownmail-email-row-link")]')[0].get("href")
    reader = html.fromstring(client.get(link).data)
    assert reader.get_element_by_id("ownmail-back-to-results").get("href") == path


def test_nothing_is_marked_when_every_message_matches(archived):
    client = client_of(archived)
    row = next(row for row in rows_of(client) if text(row, "ownmail-conversation-count") == "3")
    assert not expand(client, row).xpath('//*[contains(@class, "ownmail-match-tag")]')


def test_copies_in_several_accounts_name_their_account(archived):
    with archived.db._connect() as conn:
        conn.execute("UPDATE emails SET account = 'second@example.test' WHERE subject = 'Quay keys'")
    client = client_of(archived)
    panels = {text(row, "ownmail-email-subject"): expand(client, row) for row in rows_of(client) if row.get("data-url")}
    accounts = {
        subject: panel.xpath('//span[@class="ownmail-email-account"]/text()') for subject, panel in panels.items()
    }
    assert accounts == {
        "Re: Quay keys": ["second@example.test", "reader@example.test"],
        "Re: Harbor plan": [],
    }


def test_unknown_conversation_is_not_found(archived):
    assert client_of(archived).get("/conversation/missing").status_code == 404


def test_collapsed_selection_holds_only_matching_archived_messages(mixed):
    """harbor3 matches too, but it is Active and has no local file to move."""
    client = client_of(mixed)
    row = rows_of(client, "/search?q=from%3Aana%40example.test")[0]
    assert text(row, "ownmail-conversation-count") == "2 of 3"
    selected = row.xpath(".//input")[0].get("value").split(",")
    assert list(names(mixed, selected).values()) == ["harbor1"]
    assert client.post("/trash-bulk", data={"ids": ",".join(selected)}).status_code == 204
    assert in_trash(mixed) == {"harbor1"}


def test_conversation_matching_only_active_mail_cannot_be_selected(mixed):
    row = rows_of(client_of(mixed), "/search?q=is%3Aactive")[0]
    checkbox = row.xpath(".//input")[0]
    assert "disabled" in checkbox.attrib
    assert checkbox.get("aria-label") == "Manage these Active messages in your mail client"


def test_conversation_names_the_server_folder_of_its_matching_active_messages(mixed):
    client = client_of(mixed)
    tree = html.fromstring(client.get("/search?q=is%3Aactive").data)
    toggle = tree.xpath('//button[contains(@class, "ownmail-conversation-toggle")]')[0]
    assert text(toggle, "ownmail-folder-tags") == "Inbox"
    assert label_of(tree, toggle).endswith("Jan 05, 2024 Inbox")
    messages = expand(client, toggle.xpath("ancestor::li")[0]).xpath('//li[contains(@class, "-conversation-message")]')
    assert [text(m, "ownmail-folder-tags") for m in messages] == [None, None, "Inbox"]
    harbor = next(r for r in rows_of(client, "/search?q=budget") if "Harbor" in text(r, "ownmail-email-subject"))
    assert text(harbor, "ownmail-conversation-count") == "1 of 3"
    assert text(harbor, "ownmail-folder-tags") is None


def test_whole_conversation_action_moves_every_archived_message(mixed):
    client = client_of(mixed)
    panel = expand(client, rows_of(client, "/search?q=label%3AWork")[1])
    button = panel.xpath("//button")[0]
    assert button.text_content() == "Move whole conversation to trash"
    assert button.get("data-on-server") == "1"
    assert client.post("/trash-bulk", data={"ids": button.get("data-ids")}).status_code == 204
    assert in_trash(mixed) == {"harbor1", "harbor2"}
    active = mixed.active_cache().list_entries()
    assert len(active) == 1 and mixed.active_cache().path(active[0]["id"]).is_file()


def test_setting_switches_to_one_row_per_message_and_is_saved(archived, tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text("web:\n  page_size: 20\n")
    client = client_of(archived, config_path=str(config))
    form = html.fromstring(client.get("/settings").data)
    assert "checked" in form.get_element_by_id("conversations").attrib
    client.post("/settings", data={"page_size": "20"})
    assert load_yaml(config)["web"]["conversations"] is False
    rows = rows_of(client)
    assert len(rows) == 7 and not any(row.get("data-url") for row in rows)
    client.post("/settings", data={"page_size": "20", "conversations": "on"})
    assert load_yaml(config)["web"]["conversations"] is True
    assert len(rows_of(client)) == 4


# ── Browser ──────────────────────────────────────────────────────────────

HELPERS = """
        const row = subject => page.locator('.ownmail-conversation', {hasText: subject});
        const toggle = subject => row(subject).locator('.ownmail-conversation-toggle');
        const summary = subject => row(subject).locator('.ownmail-email-checkbox input').first();
        const messages = subject => row(subject).locator('.ownmail-conversation-message');
        const open = async subject => {
            await toggle(subject).click();
            await messages(subject).first().waitFor();
        };
        const boxes = subject => messages(subject).locator('input').evaluateAll(
            all => all.map(box => box.disabled ? 'off' : box.checked));
        const state = subject => summary(subject).evaluate(box => box.indeterminate ? 'mixed' : box.checked);
        const bar = async () => (await page.locator('#ownmail-selection-count').textContent()).trim();
"""


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("web:\n  page_size: 20\n")
    return path


def browse(node, archive, config, assertions):
    run_browser(node, archive, config, PassthroughSanitizer(), HELPERS + assertions, conversations=True)


def test_selection_scope_follows_matches_and_single_messages(browser_node, mixed, config):
    browse(
        browser_node,
        mixed,
        config,
        """
        await page.goto(input.base + '/search?q=from%3Aana%40example.test');
        await summary('Harbor').check();
        assert.equal(await bar(), '1 message selected');

        // Opening the row shows which message that was; Active mail stays out.
        await open('Harbor');
        assert.deepEqual(await boxes('Harbor'), [true, false, 'off']);
        assert.equal(await state('Harbor'), true);

        await messages('Harbor').locator('input').nth(1).check();
        assert.equal(await bar(), '2 messages selected');
        assert.equal(await state('Harbor'), 'mixed');

        // Closing the row keeps the selection.
        await toggle('Harbor').click();
        assert.equal(await messages('Harbor').first().isVisible(), false);
        assert.equal(await bar(), '2 messages selected');

        // The row's own checkbox goes back to the matching messages.
        await summary('Harbor').click();
        assert.equal(await bar(), '1 message selected');

        await page.locator('#ownmail-select-all').check();
        assert.equal(await bar(), '2 messages selected');
        assert.equal(await state('Quay'), true);
        await page.getByRole('button', {name: 'Clear selection'}).click();
        assert.equal(await page.locator('#ownmail-toolbar-actions').isVisible(), false);
        assert.deepEqual(await boxes('Harbor'), [false, false, 'off']);
        """,
    )


def test_shift_click_selects_a_range_across_conversations(browser_node, archived, config):
    browse(
        browser_node,
        archived,
        config,
        """
        await page.goto(input.base + '/search');
        const rows = page.locator('#ownmail-email-list > li');
        const box = n => rows.nth(n).locator('.ownmail-email-checkbox input').first();
        await box(0).click();
        await box(3).click({modifiers: ['Shift']});
        assert.equal(await bar(), '7 messages selected');
        await box(1).click({modifiers: ['Shift']});
        assert.deepEqual(await page.locator('#ownmail-email-list input').evaluateAll(all => all.map(b => b.checked)),
            [true, false, false, false]);
        """,
    )


@pytest.mark.parametrize(
    ("action", "question", "trashed"),
    [
        (
            "await summary('Harbor').check(); await page.getByRole('button', {name: 'Move selected messages to trash'})",
            "Move 1 email(s) to trash?",
            {"harbor2"},
        ),
        (
            "await open('Harbor'); await row('Harbor').getByRole('button', {name: 'Move whole conversation to trash'})",
            "Move the whole conversation (2 email(s)) to trash? 1 Active email(s) on the mail server stay there.",
            {"harbor1", "harbor2"},
        ),
    ],
    ids=["matching", "whole"],
)
def test_trash_actions_state_and_move_their_own_scope(browser_node, mixed, config, action, question, trashed):
    browse(
        browser_node,
        mixed,
        config,
        """
        const questions = [];
        page.on('dialog', dialog => questions.push(dialog.message()));
        await page.goto(input.base + '/search?q=budget');
        await navigate(async () => { __ACTION__.click(); });
        assert.deepEqual(questions, ['__QUESTION__']);
        """.replace("__ACTION__", action).replace("__QUESTION__", question),
    )
    assert in_trash(mixed) == trashed


@pytest.mark.parametrize("way_back", ["link", "browser"])
def test_returning_restores_position_and_expansion(browser_node, tmp_path, config, way_back):
    filler = [mail(f"filler{n}", "dee", f"Filler {n}", f"{n:02} Mar 2024") for n in range(1, 19)]
    archive, _ = archive_of(tmp_path, [*test_conversations.MESSAGES[:5], *filler])
    browse(
        browser_node,
        archive,
        config,
        """
        // Without this, Chromium may restore the page from memory with its rows open.
        await page.addInitScript(() => window.addEventListener('unload', () => {}));
        await page.setViewportSize({width: 1000, height: 400});
        await page.goto(input.base + '/search');
        await open('Harbor');
        const opened = messages('Harbor').nth(1).locator('a.ownmail-email-row-link');
        await opened.scrollIntoViewIfNeeded();
        const before = await page.evaluate(() => window.scrollY);
        assert(before > 0);
        await navigate(() => opened.click());
        assert(page.url().includes('/email/'));
        if ('__WAY__' === 'link') await navigate(() => page.locator('#ownmail-back-to-results').press('Enter'));
        else await page.goBack();
        await messages('Harbor').first().waitFor();
        assert.equal(await toggle('Harbor').getAttribute('aria-expanded'), 'true');
        await page.waitForFunction(y => window.scrollY === y, before);
        if ('__WAY__' === 'link') assert(await opened.evaluate(link => link === document.activeElement));
        """.replace("__WAY__", way_back),
    )


def test_keyboard_opens_selects_and_closes_a_conversation(browser_node, archived, config):
    browse(
        browser_node,
        archived,
        config,
        """
        await page.goto(input.base + '/search?q=budget');
        await summary('Harbor').focus();
        await page.keyboard.press('Tab');
        assert(await toggle('Harbor').evaluate(button => button === document.activeElement));
        assert.notEqual(await toggle('Harbor').evaluate(button => getComputedStyle(button).outlineStyle), 'none');
        await page.keyboard.press('Enter');
        await messages('Harbor').first().waitFor();
        await page.getByRole('button', {name: /1 of 3 messages match Re: Harbor plan/, expanded: true}).waitFor();
        assert(await toggle('Harbor').evaluate(button => button === document.activeElement));

        // Opened messages follow their row in Tab order.
        const reached = [];
        for (let press = 0; press < 5; press++) {
            await page.keyboard.press('Tab');
            reached.push(await page.evaluate(() => document.activeElement.getAttribute('aria-label') ||
                document.activeElement.textContent.trim()));
        }
        assert.deepEqual(reached.slice(0, 3), [
            'Move whole conversation to trash', 'Select Harbor plan from Ana Reyes, Jan 01, 2024', 'Ana Reyes']);
        await page.getByRole('link', {name: /Re: Harbor plan Jan 03, 2024 Match/}).waitFor();
        await messages('Harbor').locator('input').first().focus();
        await page.keyboard.press('Space');
        assert.equal(await bar(), '1 message selected');

        await toggle('Harbor').focus();
        await page.keyboard.press('Space');
        assert.equal(await toggle('Harbor').getAttribute('aria-expanded'), 'false');
        await page.keyboard.press('Tab');
        assert(await page.evaluate(() => !document.activeElement.closest('.ownmail-conversation-panel')));
        """,
    )


@pytest.mark.parametrize("width", [1180, 390])
def test_open_row_stands_out_and_closes_from_any_part(browser_node, mixed, config, width):
    browse(
        browser_node,
        mixed,
        config,
        """
        await page.setViewportSize({width: __WIDTH__, height: 844});
        await page.goto(input.base + '/search');
        const background = locator => locator.evaluate(node => {
            const clear = 'rgba(0, 0, 0, 0)';
            while (node.parentElement && getComputedStyle(node).backgroundColor === clear) node = node.parentElement;
            return getComputedStyle(node).backgroundColor;
        });
        const link = toggle('Harbor');
        for (const part of ['conversation-participants', 'conversation-count', 'folder-tag', 'email-subject', 'email-date']) {
            await open('Harbor');
            const box = await row('Harbor').locator('.ownmail-' + part).first().boundingBox();
            await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
            assert.equal(await link.getAttribute('aria-expanded'), 'false', part);
            assert.equal(await messages('Harbor').first().isVisible(), false, part);
        }

        await open('Harbor');
        await page.mouse.move(0, 0);
        await link.evaluate(button => button.blur());
        for (const dark of [false, true]) {
            await page.evaluate(dark => document.documentElement.classList.toggle('ownmail-dark', dark), dark);
            const opened = await background(link);
            assert.notEqual(opened, await background(toggle('Quay')));
            assert.notEqual(opened, await background(messages('Harbor').first()));
        }
        """.replace("__WIDTH__", str(width)),
    )


def test_failed_expansion_reports_and_can_be_retried(browser_node, archived, config):
    browse(
        browser_node,
        archived,
        config,
        """
        await page.goto(input.base + '/search');
        await page.route('**/conversation/**', route => route.fulfill({status: 500, body: ''}));
        await toggle('Harbor').click();
        await page.getByRole('alert').getByText('Could not open this conversation.').waitFor();
        assert.equal(await toggle('Harbor').getAttribute('aria-expanded'), 'false');
        await page.unroute('**/conversation/**');
        await page.route('**/conversation/**', route => route.fulfill({status: 503, body: ''}));
        await toggle('Harbor').click();
        await page.getByRole('alert').getByText('took too long').waitFor();
        await page.unroute('**/conversation/**');
        await open('Harbor');
        assert.equal(await messages('Harbor').count(), 3);
        """,
    )


def test_long_press_on_a_phone_selects_the_matching_messages(browser_node, archived, config):
    browse(
        browser_node,
        archived,
        config,
        """
        await page.setViewportSize({width: 390, height: 844});
        await page.goto(input.base + '/search?q=budget');
        assert.equal(await summary('Harbor').isVisible(), false);
        await toggle('Harbor').evaluate(button => {
            const touch = new Touch({identifier: 1, target: button, clientX: 50, clientY: 50});
            button.dispatchEvent(new TouchEvent('touchstart', {touches: [touch], changedTouches: [touch], bubbles: true}));
        });
        await page.waitForFunction(() => !document.getElementById('ownmail-toolbar-actions').hidden);
        assert.equal(await bar(), '1 message selected');
        assert.equal(await toggle('Harbor').getAttribute('aria-expanded'), 'false');
        """,
    )
