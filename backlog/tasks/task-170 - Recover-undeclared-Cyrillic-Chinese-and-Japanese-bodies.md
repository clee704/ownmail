---
id: TASK-170
title: 'Recover undeclared Cyrillic, Chinese and Japanese bodies'
status: Done
assignee: []
created_date: '2026-12-22 11:42'
updated_date: '2026-12-22 12:39'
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
- [x] #1 Undeclared windows-1251, KOI8-R, GB2312 and Shift_JIS sentences keep their text in display and indexing
- [x] #2 The recovery tests in tests/test_body_charset.py pass unchanged
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Reproduce the garbling and measure the current error rate per charset on invented sentences.
2. Before the CP949 attempt, accept Shift_JIS, Cyrillic or Chinese only on strong evidence, and never when the Korean reading contains only Hangul.
3. Measure error rates again, with Korean words, sentences and Hanja-mixed text as the control, and measure decoding speed.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Option 1, limited to strong evidence. ownmail/legacy_charset.py names Shift_JIS from its kana, windows-1251 or KOI8-R from word shape and common letters, and GB2312 from common characters. Common Hangul counts against the last three. A body that reads as Hangul without Hanja is never named as Russian or Chinese, and only kana can name it Shift_JIS. With too little evidence, the previous order applies.

Errors on invented sentences, single words included (all of the Cyrillic and Japanese and nearly all of the Chinese ones failed before):
- windows-1251: 7 of 70. KOI8-R: 7 of 70.
- GB2312: 8 of 80.
- Shift_JIS: 4 of 45.
Another 216 Russian, 216 Chinese and 125 Japanese sentences built from word lists had no errors. The failures are short, such as a one-word greeting, or Japanese in kanji only. Those stay garbled as before.

Korean: about 1,500 invented words and sentences in EUC-KR and CP949, including Hanja, and several hundred thousand random mixtures of Hangul and Hanja. No word or sentence is read as another charset by this change. In the random mixtures, about 1 in 20,000 meaningless six-character Hanja strings is. Chat such as ㅋㅋㅋ was garbled before and is now kept. A few Korean words whose bytes are also valid UTF-8 are still read as UTF-8, as before; filed as TASK-174.

No realistic sample in Western European, Central European, Greek, Hebrew, Arabic, Thai, Big5 or EUC-JP charsets lost a correct reading. About 1 in 2,000 random strings made only of accented Latin-1 letters does.

Decoding time, new/old: ASCII and UTF-8 unchanged, EUC-KR 1.2 to 1.4, Korean with Hanja 1.8 to 5.4, Latin-1 3.2 to 4.9, Russian 2.8 to 3.7, GB2312 1.9 to 2.0, Shift_JIS 0.4 to 0.8. The largest increase was under 2 ms per body, because only the first 8 KB of legacy text is judged. Only undeclared legacy bodies pay it.

The existing recovery tests pass unchanged. The new tests failed in a scratch copy with each rule removed. Mail indexed before the fix needs a full index rebuild.
<!-- SECTION:NOTES:END -->
