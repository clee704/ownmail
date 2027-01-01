"""Browser regressions for selecting a range of rows in message lists."""

import pytest

from tests import test_list_density, test_ui_shell

shell_app = test_ui_shell.shell_app

HELPERS = """
await visit('/search?q=annual');
const boxes = page.locator('.ownmail-email-checkbox input');
const click = (row, ...modifiers) => boxes.nth(row).click({modifiers});
const expectSelected = async rows => {
    assert.deepEqual(await boxes.evaluateAll(all => all.flatMap((box, row) => box.checked ? [row] : [])), rows);
    assert.equal(await page.locator('#ownmail-selected-count').textContent(), String(rows.length));
    assert.equal(await page.locator('#ownmail-toolbar-actions').isVisible(), rows.length > 0);
};
"""


@pytest.fixture
def selection_app(shell_app):
    """Six listed messages; the one in row 2 is still on the server and cannot be selected."""
    app, archive = shell_app
    archive.search.return_value = [
        (f"message-{row}", "message.eml", "Annual review", "sender@example.com", "2024-01-15", "Message body", 0)
        for row in range(6)
    ]
    active = {"cache_id": "message-2", "roles": ["inbox"]}
    type(archive).active_info = lambda self, email_id: dict(active) if email_id == "message-2" else None
    return app


@pytest.mark.parametrize(
    "steps",
    [
        pytest.param("await click(3); await click(5, 'Shift'); await expectSelected([3, 4, 5]);", id="forwards"),
        pytest.param("await click(5); await click(3, 'Shift'); await expectSelected([3, 4, 5]);", id="backwards"),
        pytest.param(
            "await click(1); await click(4, 'Shift'); await expectSelected([1, 3, 4]);", id="skips-disabled-row"
        ),
        pytest.param(
            """
            await page.locator('#ownmail-select-all').click();
            await click(1);
            await click(4, 'Shift');
            await expectSelected([0, 5]);
            """,
            id="deselects",
        ),
        pytest.param(
            """
            await click(0);
            await page.getByLabel('Clear selection').click();
            await click(3, 'Shift');
            await expectSelected([3]);
            await click(5, 'Shift');
            await expectSelected([3, 4, 5]);
            """,
            id="restarts-after-clear",
        ),
        pytest.param(
            """
            await boxes.nth(3).focus();
            await page.keyboard.press('Space');
            await boxes.nth(5).focus();
            await page.keyboard.press('Shift+Space');
            await expectSelected([3, 4, 5]);
            """,
            id="keyboard",
        ),
        pytest.param(
            """
            await click(3);
            await click(5);
            await expectSelected([3, 5]);
            await click(3);
            await expectSelected([5]);
            """,
            id="plain-clicks",
        ),
        pytest.param(
            """
            const labels = page.locator('.ownmail-email-checkbox');
            const position = {x: 2, y: 2};
            await labels.nth(3).click({position});
            await labels.nth(5).click({position, modifiers: ['Shift']});
            await expectSelected([3, 4, 5]);
            """,
            id="beside-the-checkbox",
        ),
    ],
)
def test_row_checkbox_selection(selection_app, browser_node, steps):
    test_list_density.run_density_browser(selection_app, browser_node, HELPERS + steps)
