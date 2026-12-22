---
id: TASK-182
title: Restore shift-click range selection in message lists
status: Done
assignee: []
created_date: '2026-12-22 14:52'
updated_date: '2026-12-22 15:01'
labels:
  - ui
dependencies: []
priority: low
ordinal: 155000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Shift-clicking a second row checkbox selects only that row instead of the range between the two. The handler in _list_selection.html reads shiftKey from the checkbox change event, and browsers set shiftKey only on click and keyboard events, so the range branch never runs. Reproduced in Chromium with synthetic mail; found during TASK-6.2 and present before it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Shift-clicking a row checkbox selects every selectable row between it and the last clicked one, checked in a browser test
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add browser tests that shift-click and press Shift+Space on row checkboxes and check the selected rows and the count.
2. Call the selection handler from the checkbox's click event, which carries shiftKey for mouse and keyboard.
3. Run the full suite and check the merge with feat/conversation-view.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The row checkbox now calls onCheckboxChange from its click event, which carries shiftKey for mouse clicks and Shift+Space. The selection script is unchanged.

Shift-clicking just beside the checkbox, still inside its label, selected page text, and Chromium then ignored the click. The label now has user-select: none.

tests/test_list_selection.py covers both, in Chromium and WebKit. Existing tests in test_ui_shell.py cover long-press selection on phones. Firefox was not tested.

feat/conversation-view moves the row markup to _message_row.html and a macro for conversation rows. Its checkboxes need the same onclick attribute after a merge.
<!-- SECTION:NOTES:END -->
