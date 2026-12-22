---
id: TASK-177
title: Show curly quotes in undeclared Windows-1252 bodies
status: Done
assignee: []
created_date: '2026-12-22 13:24'
updated_date: '2026-12-22 13:31'
labels:
  - parser
dependencies: []
priority: low
ordinal: 150000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A body in Windows-1252 that declares Latin-1 or no charset turns curly quotes, en dashes and the euro sign into invisible control characters, in display and in the index. Found while working on TASK-173 with a synthetic sentence; the behavior is older.

Cause: _decode_body decodes with iso-8859-1, where bytes 0x80 to 0x9F are control characters. Browsers read a Latin-1 label as Windows-1252.

Recommendation: decode as Windows-1252 wherever Latin-1 is chosen, and keep Latin-1 when one of the five unassigned bytes appears.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Undeclared and Latin-1 bodies with Windows-1252 punctuation show it in display and indexing
- [x] #2 tests/test_body_charset.py and tests/test_legacy_charset.py pass
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add failing display and indexing tests for undeclared and Latin-1 bodies, including long French bodies.
2. Return the Windows-1252 reading wherever Latin-1 is chosen; keep Latin-1 when an unassigned byte appears.
3. Compare the decoding of synthetic Korean, Russian, Chinese and Japanese text with the previous code.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
_try_decode returns the Windows-1252 reading wherever Latin-1 is accepted, for undeclared text, a Latin-1 header and a Latin-1 HTML meta tag. A body with one of the five unassigned bytes stays Latin-1. The Windows-1252 entry after Latin-1 in the fallback order could never apply, so it is gone.

That alone left long undeclared French bodies as Chinese: GBK accepts every byte pair in l’été and in été followed by an ellipsis or dash. reads_as_western now accepts those pairs as well. tests/test_windows1252.py fails without each part.

Synthetic Korean, Russian, Chinese and Japanese text was decoded with the old and new code, undeclared, declared correctly and declared wrongly, as plain text and HTML. It included every Hangul syllable alone and between Latin letters. No text that was read correctly changed. Some text that was already unreadable, such as Korean declared as Latin-1, now shows Windows-1252 symbols where it had control characters.

Existing mail needs a full index rebuild (ownmail rebuild --force) before search finds the corrected words.
<!-- SECTION:NOTES:END -->
