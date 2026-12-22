---
id: TASK-169
title: Keep undeclared UTF-8 bodies in every script
status: To Do
assignee: []
created_date: '2026-12-22 11:29'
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
- [ ] #1 UTF-8 plain and HTML bodies in Greek, Arabic, Hebrew, Devanagari, Thai and Polish with no declaration, US-ASCII or Latin-1 keep their text in display and indexing
- [ ] #2 Short undeclared legacy bodies in tests/test_body_charset.py are still recovered
<!-- AC:END -->
