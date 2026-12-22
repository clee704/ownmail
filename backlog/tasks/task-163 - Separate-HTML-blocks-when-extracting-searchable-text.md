---
id: TASK-163
title: Separate HTML blocks when extracting searchable text
status: Done
assignee: []
created_date: '2026-12-22 11:17'
updated_date: '2026-12-22 11:31'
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
- [x] #1 Words in adjacent paragraphs, table cells, list items and <br> lines are each found
- [x] #2 A word split by inline markup is still found as one word
- [x] #3 Remove the strict xfail marks naming this task in tests/test_search_recall.py
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add failing cases for paragraphs, table cells, list items and <br>, plus a word split by inline markup
2. In _strip_html, collect the text in one walk and add a space at the edges of block elements
3. Give the regex fallback the same rule, because lxml rejects HTML that starts with an XML declaration
4. Compare output and speed with the old code on synthetic HTML
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Option 1. _strip_html puts a space before each opening and closing block-level tag in the source, then parses it as before. Changing the parsed tree instead fails on text with control characters, which lxml refuses to store.

The regex fallback now follows the same rule and keeps a word split by inline markup whole. It runs for every HTML body that starts with an XML declaration, because lxml rejects those.

Hidden preview text is still searchable, and style, script, head and noscript contents are still dropped. Apart from added spaces, the new text matches the old output on 3000 generated HTML fragments.

Verified: the new cases failed before the fix. In a scratch copy, treating inline tags as blocks and leaving <br> out each made tests fail. Parsing 400 synthetic messages took 1.04 times as long as before, and importing them 1.02 times.

Mail indexed before this change needs a full index rebuild.
<!-- SECTION:NOTES:END -->
