---
id: TASK-180
title: Read messages whose charset name holds a null character
status: To Do
assignee: []
created_date: '2026-12-22 14:04'
labels:
  - parser
dependencies: []
priority: low
ordinal: 153000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The message page and the JSON output fail when a charset name holds a null character, for example Content-Type: text/plain; charset="a\0b". The index stores the message without its body text. Found while working on TASK-178 with synthetic messages; the behavior is older.

Cause: Python raises ValueError for a codec name with a null character, while the decoders catch only LookupError and UnicodeError.

Recommendation: treat such a charset as unknown in the shared decoders, _detect_charset, _try_decode and _decode_body, and in _inline_content_type.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A synthetic message whose body declares such a charset is displayed, indexed and returned as JSON with its body
- [ ] #2 An attachment name in such a charset does not make the message page fail
<!-- AC:END -->
