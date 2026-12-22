---
id: TASK-170
title: 'Recover undeclared Cyrillic, Chinese and Japanese bodies'
status: To Do
assignee: []
created_date: '2026-12-22 11:42'
labels:
  - search
  - parser
dependencies: []
priority: low
type: bug
ordinal: 143000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A windows-1251, KOI8-R, GB2312 or Shift_JIS body that declares no charset is displayed and indexed as unrelated CJK characters. A short one becomes Latin-1 symbols.

Cause: _decode_body tries CP949 first, and CP949 accepts most of these bytes. The readability check accepts any CJK result.

Options:
1. Compare the candidate decodings by how common their characters are, and pick the best one.
2. Leave undeclared legacy text alone, since any choice is a guess.

Recommendation: option 1, if real archives hold such mail. Mail indexed before the fix needs a full index rebuild. Found while checking TASK-169 against synthetic legacy text; the behavior is older than that change.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Undeclared windows-1251, KOI8-R, GB2312 and Shift_JIS sentences keep their text in display and indexing
- [ ] #2 The recovery tests in tests/test_body_charset.py pass unchanged
<!-- AC:END -->
