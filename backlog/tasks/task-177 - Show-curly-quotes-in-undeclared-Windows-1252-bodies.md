---
id: TASK-177
title: Show curly quotes in undeclared Windows-1252 bodies
status: To Do
assignee: []
created_date: '2026-12-22 13:24'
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
- [ ] #1 Undeclared and Latin-1 bodies with Windows-1252 punctuation show it in display and indexing
- [ ] #2 tests/test_body_charset.py and tests/test_legacy_charset.py pass
<!-- AC:END -->
