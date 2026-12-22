---
id: TASK-162
title: Keep correctly declared UTF-8 bodies in every script
status: Done
assignee: []
created_date: '2026-12-22 11:17'
updated_date: '2026-12-22 11:29'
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
- [x] #1 Declared UTF-8 plain and HTML bodies in Greek, Arabic, Hebrew, Devanagari, Thai and Polish keep their text in display and indexing
- [x] #2 Wrong-charset recovery and control-character rejection tests in tests/test_body_charset.py still pass
- [x] #3 Remove the strict xfail marks naming this task in tests/test_search_recall.py
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add failing display and indexing cases for declared UTF-8 bodies in the affected scripts
2. In _decode_body, judge a body that decodes as its declared UTF-8 by its share of control characters
3. Keep the block list for every guessed charset, and add recovery cases for legacy text declared as UTF-8
4. Compare parsing speed on a synthetic batch
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Option 1. A body that decodes as strict UTF-8 under a UTF-8 declaration, from the header or an HTML meta tag, is now kept unless more than 30% of its first 1000 characters are control characters. The recommendation rejected any control character; one stray form feed would then still garble a Greek body, so the existing threshold stays.

Guessed charsets still use the block list, so the recovery of wrongly declared bodies is unchanged. A few legacy bytes that also happen to be valid UTF-8 now follow the declaration.

Verified: the new display and indexing cases failed before the fix. In a scratch copy, removing the control check or decoding leniently made the matching tests fail. Parsing 400 synthetic messages took 0.88 times as long as before, and importing them 0.97 times.

Bodies in UTF-8 without a declaration, or labeled US-ASCII or Latin-1, still go through the block list; filed separately.

Mail indexed before this change needs a full index rebuild.
<!-- SECTION:NOTES:END -->
