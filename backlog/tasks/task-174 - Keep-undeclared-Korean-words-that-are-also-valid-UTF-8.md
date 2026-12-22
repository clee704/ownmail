---
id: TASK-174
title: Keep undeclared Korean words that are also valid UTF-8
status: Done
assignee: []
created_date: '2026-12-22 12:39'
updated_date: '2026-12-22 13:24'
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
- [x] #1 An undeclared HTML body holding only 치킨 is displayed and indexed as Korean
- [x] #2 Undeclared UTF-8 text in Western languages keeps its text
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. List the KS X 1001 Hangul syllables whose bytes are valid UTF-8, and the real UTF-8 words that share those bytes.
2. Add failing tests for HTML bodies such as 치킨, and tests for UTF-8 words that must not change.
3. Prefer Korean only where no word of the Western languages has the same bytes. Record what stays ambiguous.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
An undeclared body that is valid UTF-8 is now read as Korean when four things hold: its UTF-8 reading has a letter from U+0100 to U+024F, its EUC-KR reading has only ASCII and Hangul, no Hangul touches an ASCII letter, and at least one syllable is common. A body that declares Latin-1 keeps its old result.

책 is left as å on purpose. Its bytes are the Swedish word å, and the same holds for 채 (ä), 처 (ó), 체 (ü) and other syllables whose bytes are accents used in Western Europe. A body that holds only one of these gives no further evidence, and a rule for it would change real UTF-8 words.

Checked with invented text, before and after:

- Korean, 1134 sentences and short bodies as HTML in EUC-KR: 15 wrong before, 12 after. As plain text: 7 before and after. What remains is 책 and its repeats, a syllable or Hanja joined to Latin letters such as USB칩, and Python's EUC-KR spelling of CP949-only syllables.
- Undeclared UTF-8 in Portuguese, Spanish, French, German, Swedish, Danish and Korean, alone and joined in threes, as text and HTML: 0 wrong before and after. Undeclared Latin-1 is unchanged from TASK-173.
- UTF-8 sentences in Czech, Latvian and Lithuanian with letters that share these bytes, such as nůž, kļūda, šį and į, keep their text as sentences.
- Of the 2350 KS X 1001 syllables alone in an HTML body, 217 were wrong before and 198 after. The 19 fixed ones are common syllables such as 치, 키, 타 and 호.

A UTF-8 body is now misread only if every non-ASCII letter stands apart from ASCII letters and one of them matches a common syllable, such as a lone ī or Ű.

Decoding time: short bodies are unchanged at 2 to 18 microseconds. A 100 KB undeclared UTF-8 Korean body goes from about 0.2 to 0.4 ms.

Mail indexed before this change needs a full index rebuild.
<!-- SECTION:NOTES:END -->
