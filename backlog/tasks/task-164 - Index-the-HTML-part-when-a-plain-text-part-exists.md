---
id: TASK-164
title: Index the HTML part when a plain-text part exists
status: Done
assignee: []
created_date: '2026-12-22 11:17'
updated_date: '2026-12-22 11:35'
labels:
  - search
  - parser
dependencies:
  - TASK-163
priority: medium
type: bug
ordinal: 137000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
parse_file skips every text/html part once it has a text/plain part. When the plain part is a stub such as 'View this message in a browser', the text the reader sees is not searchable.

Options:
1. Index both parts always. Simple, but the index grows and ranking counts repeated words twice.
2. Index the plain part plus only the HTML words that it lacks. Phrases that exist only in the HTML part can still miss.
3. Index the HTML part when the plain part is much shorter, which needs a threshold.

Recommendation: option 1, after measuring index size on synthetic mail. Snippets should keep preferring the plain part. It builds on the text extraction fixed in TASK-163. Mail indexed before the fix needs a full index rebuild. Found by the TASK-161 recall corpus.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Text present only in the HTML part of a multipart/alternative message is found
- [x] #2 Snippets still come from the plain part when it has text
- [x] #3 Remove the strict xfail marks naming this task in tests/test_search_recall.py
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Measure index size and speed on synthetic mail with both parts indexed
2. Add failing cases for HTML-only text beside a plain part, in either part order, and for the stored snippet
3. Collect plain and HTML text separately in parse_file, and build the stored snippet from the plain part
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Option 1, except that HTML text which only repeats a run of whole words from the plain text is not indexed again. No search loses a match, because the words and their order are already indexed. HTML that differs from the plain text anywhere is indexed in full.

Index size on 1500 synthetic messages, all with both parts: 836 KiB with the plain part only, 1393 KiB with both parts always, 1198 KiB with exact repeats left out.

parse_file now returns the stored snippet, and every indexing path uses it. Previews are chosen as before: text parts in order, with HTML only when no text comes before it. A blank plain part no longer hides the HTML preview, and a plain footer after an HTML body does not replace it. An HTML part sent before its plain alternative still leads the preview.

HTML attachments beside body text are still searched by name only. JSON reading and the web reader do not use this path and are unchanged.

test_multipart_prefers_plain_text asserted that HTML text stays out of the index. That is the bug, so the test now expects both parts in the body and the plain part in the snippet. A duplicate of it in tests/test_additional_coverage.py is removed.

Verified: the new cases failed before the fix. In a scratch copy, keeping repeats, matching parts of words, indexing attached pages and changing the preview choice each made tests fail. On 400 synthetic messages, half with both parts, parsing took 1.22 times as long as before and importing 1.09 times, because HTML beside plain text is now parsed.

Mail indexed before this change needs a full index rebuild.
<!-- SECTION:NOTES:END -->
