---
id: TASK-174
title: Keep undeclared Korean words that are also valid UTF-8
status: To Do
assignee: []
created_date: '2026-12-22 12:39'
labels:
  - parser
dependencies: []
priority: low
ordinal: 147000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A few undeclared EUC-KR words are also valid UTF-8 and are read as Latin letters. An HTML body that holds only 치킨 shows ġŲ, and a body that holds only 책 shows å. Found while working on TASK-170; the behavior is older.

Cause: _try_undeclared_utf8 accepts a valid UTF-8 reading before it checks for Korean. The check for all-Hangul text runs only when the UTF-8 reading fails the readability test, and ASCII markup makes that test pass.

The bytes are ambiguous, so any rule is a guess. It affects bodies whose Korean text consists only of such words.

Recommendation: prefer Korean when every non-ASCII character reads as a common Hangul syllable and the UTF-8 reading holds only a few Latin letters. Check real UTF-8 words such as å and â first.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An undeclared HTML body holding only 치킨 is displayed and indexed as Korean
- [ ] #2 Undeclared UTF-8 text in Western languages keeps its text
<!-- AC:END -->
