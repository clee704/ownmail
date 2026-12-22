---
id: TASK-164
title: Index the HTML part when a plain-text part exists
status: To Do
assignee: []
created_date: '2026-12-22 11:17'
updated_date: '2026-12-22 11:19'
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
- [ ] #1 Text present only in the HTML part of a multipart/alternative message is found
- [ ] #2 Snippets still come from the plain part when it has text
- [ ] #3 Remove the strict xfail marks naming this task in tests/test_search_recall.py
<!-- AC:END -->
