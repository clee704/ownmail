---
id: TASK-163
title: Separate HTML blocks when extracting searchable text
status: To Do
assignee: []
created_date: '2026-12-22 11:17'
labels:
  - search
  - parser
dependencies: []
priority: high
type: bug
ordinal: 136000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
HTML mail written without whitespace between elements is indexed as one long word. '<p>First</p><p>Second</p>' becomes 'FirstSecond', so searches for either word can miss. Table cells and <br> behave the same way. Snippets and JSON reading use the same text.

Cause: EmailParser._strip_html calls lxml text_content(), which adds nothing between elements.

Options:
1. Add a space around block-level elements, table cells and <br>, and leave inline elements alone so 'in<b>voice</b>' stays one word.
2. Join every text node with a space, which splits words that contain inline markup.

Recommendation: option 1. Mail indexed before the fix needs a full index rebuild. Found by the TASK-161 recall corpus.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Words in adjacent paragraphs, table cells, list items and <br> lines are each found
- [ ] #2 A word split by inline markup is still found as one word
- [ ] #3 Remove the strict xfail marks naming this task in tests/test_search_recall.py
<!-- AC:END -->
