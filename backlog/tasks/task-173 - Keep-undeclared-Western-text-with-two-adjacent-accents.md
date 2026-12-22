---
id: TASK-173
title: Keep undeclared Western text with two adjacent accents
status: Done
assignee: []
created_date: '2026-12-22 12:39'
updated_date: '2026-12-22 13:18'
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
- [x] #1 Undeclared Latin-1 sentences with adjacent accents keep their text in display and indexing
- [x] #2 tests/test_body_charset.py and tests/test_legacy_charset.py pass unchanged
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Measure errors on synthetic sentences in Korean and six Western languages, alone and joined into longer bodies.
2. Add failing tests for display and indexing.
3. Skip the Korean, Chinese and Japanese attempts when every high byte reads as a Latin-1 accent or punctuation mark inside Western text, and measure again.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
_decode_body now asks reads_as_western before it tries EUC-KR, CP949, GBK and the other multibyte charsets. The function accepts a body only when every run of non-ASCII bytes is one character, an accented letter beside « », ¡ or ¿, or two accented letters inside a word. One other run, such as any ordinary Korean word, keeps the old order. The Hangul test in the recommendation was not usable: ÇÕ in OPÇÕES reads as the common syllable 합, so uppercase pairs are limited to known ones instead.

Errors on invented sentences, before and after, with the same counts for plain text and HTML:

- Portuguese 18 of 40, Spanish 9 of 34, French 3 of 39, German 12 of 40, Swedish 2 of 30: now 0. Danish 3 of 28: now 1.
- 300 longer bodies of eight sentences per language: Portuguese 34, Spanish 2, French 1, German 34 and Swedish 54 wrong, now 0. Danish 28, now 11. These were mostly read as Chinese because they hold more than ten accents.
- Korean, 1134 sentences and short bodies in EUC-KR: 7 wrong as text and 15 as HTML, before and after. Those are the words of TASK-174 and Python's EUC-KR spelling of CP949-only syllables.
- Undeclared UTF-8 in the six languages and Korean: 0 before and after.

Every KS X 1001 Hangul syllable was also decoded alone and beside Latin letters. Alone, doubled or after Latin letters, nothing changed. New misreadings need a body that holds nothing else in Korean: 플 between capital Latin letters, or one of about a dozen syllables such as 와 directly before a lowercase Latin letter.

Remaining: SMÅØERNE, because ÅØ reads as the Hangul syllable 텍, and any body that contains it.

Decoding time: short bodies take 2 to 4 microseconds longer (about 16 to 19). A 100 KB German body goes from 2.8 to 8.4 ms; a 100 KB Korean body stays at 3.6 ms and UTF-8 is unchanged.

Mail indexed before this change needs a full index rebuild.
<!-- SECTION:NOTES:END -->
