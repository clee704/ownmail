---
id: TASK-162
title: Keep correctly declared UTF-8 bodies in every script
status: To Do
assignee: []
created_date: '2026-12-22 11:17'
labels:
  - search
  - parser
dependencies: []
priority: high
type: bug
ordinal: 135000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Correctly declared UTF-8 bodies written mostly in Greek, Arabic, Hebrew, Devanagari, Thai, Armenian or Georgian are garbled in display and in the index, so no word in them can be found. Polish words dense in letters outside Latin-1 fail the same way.

Cause: _validate_decoded_text in ownmail/parser.py counts only a list of Unicode blocks as readable. A body in any other script falls below the 70% threshold, and _decode_body then accepts a legacy charset such as CP949 or GB2312. TASK-126 added Cyrillic to the same list.

Options:
1. Accept a body that decodes as strict UTF-8 when UTF-8 is declared, unless it holds control characters. Strict UTF-8 rarely accepts text from another charset.
2. Judge readability by Unicode category instead of a block list, for every charset. This changes the recovery of wrongly declared bodies.
3. Keep adding blocks, which leaves the next script broken.

Recommendation: option 1. Mail indexed before the fix needs a full index rebuild. Found by the TASK-161 recall corpus.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Declared UTF-8 plain and HTML bodies in Greek, Arabic, Hebrew, Devanagari, Thai and Polish keep their text in display and indexing
- [ ] #2 Wrong-charset recovery and control-character rejection tests in tests/test_body_charset.py still pass
- [ ] #3 Remove the strict xfail marks naming this task in tests/test_search_recall.py
<!-- AC:END -->
