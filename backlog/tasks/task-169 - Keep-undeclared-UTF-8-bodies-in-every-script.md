---
id: TASK-169
title: Keep undeclared UTF-8 bodies in every script
status: Done
assignee: []
created_date: '2026-12-22 11:29'
updated_date: '2026-12-22 11:41'
labels:
  - search
  - parser
dependencies:
  - TASK-162
priority: medium
type: bug
ordinal: 142000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
UTF-8 bodies that declare no charset, US-ASCII or Latin-1 are garbled when most of their letters are Greek, Arabic, Hebrew, Devanagari, Thai or another script outside the block list in _validate_decoded_text. TASK-162 fixed only bodies that declare UTF-8.

Cause: _decode_body tries UTF-8 first for these bodies, but the block list rejects the result, and CP949, GB2312 or Latin-1 is accepted instead.

A few legacy bytes can also be valid UTF-8, so accepting every strict UTF-8 result could break short undeclared bodies.

Options:
1. Accept strict UTF-8 without a declaration once the body has enough multi-byte sequences to rule out a coincidence.
2. Accept it always, and let the short ambiguous bodies change.

Recommendation: option 1. Mail indexed before the fix needs a full index rebuild.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 UTF-8 plain and HTML bodies in Greek, Arabic, Hebrew, Devanagari, Thai and Polish with no declaration, US-ASCII or Latin-1 keep their text in display and indexing
- [x] #2 Short undeclared legacy bodies in tests/test_body_charset.py are still recovered
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Test undeclared, US-ASCII and Latin-1 UTF-8 bodies per script, and Korean bytes that are also valid UTF-8.
2. In _decode_body, accept strict UTF-8 without a UTF-8 declaration from three multi-byte characters on, unless the bytes read as Hangul in EUC-KR.
3. Compare decoding of legacy text before and after, and time it.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Option 1. A body whose UTF-8 reading fails the script check is now accepted as strict UTF-8 from three continuation bytes on (three Greek letters, two Thai letters or one emoji). This applies to bodies with no declaration, US-ASCII or Latin-1.

One exception: bytes that EUC-KR reads as only Hangul stay Korean, because words such as 치킨 are valid UTF-8 at any length.

Checked against the previous decoder:
- Samples in windows-1252, windows-1251, KOI8-R, EUC-KR, Shift_JIS, GB2312, Big5, EUC-JP, Greek, Hebrew, Arabic and Thai charsets: no realistic sample decodes differently.
- 60,000 random strings of 1 to 8 non-ASCII characters in each of six charsets: no Korean, Chinese, Japanese or Cyrillic string that was recovered is lost. About 1 in 2,000 random windows-1252 strings is lost, all made only of accented letters and symbols such as É™.

Decoding time, new/old: ASCII 0.16, Latin-1 1.01, EUC-KR 1.02, UTF-8 Korean 0.38, UTF-8 Greek 0.41. ASCII and UTF-8 bodies are faster in this comparison.

Mail indexed before the fix needs a full index rebuild. Undeclared Cyrillic, Greek, Hebrew, Arabic, Thai, GB2312 and Shift_JIS bodies were garbled before and still are; see TASK-170.
<!-- SECTION:NOTES:END -->
