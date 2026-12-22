---
id: TASK-173
title: Keep undeclared Western text with two adjacent accents
status: To Do
assignee: []
created_date: '2026-12-22 12:39'
labels:
  - parser
dependencies: []
priority: medium
ordinal: 146000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A Latin-1 body that declares no charset and holds two adjacent accented letters can gain a Hanja character. In Portuguese, situação becomes situa豫o in display and search. Found while working on TASK-170; the behavior is older.

Cause: _decode_body tries EUC-KR before Latin-1. EUC-KR accepts the two accent bytes as one character, although Latin letters surround them.

Recommendation: prefer Latin-1 when the high bytes sit inside Latin words and the EUC-KR reading holds no common Hangul. The Korean tests in tests/test_legacy_charset.py must keep passing. Mail indexed before the fix needs a full index rebuild.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Undeclared Latin-1 sentences with adjacent accents keep their text in display and indexing
- [ ] #2 tests/test_body_charset.py and tests/test_legacy_charset.py pass unchanged
<!-- AC:END -->
