---
id: TASK-175
title: Show messages whose text holds an unpaired surrogate
status: To Do
assignee: []
created_date: '2026-12-22 13:10'
labels:
  - parser
dependencies: []
priority: low
ordinal: 148000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A message page returns a server error when the body decodes to an unpaired surrogate such as U+DC00. The UTF-7 and unicode_escape codecs accept such text, so a sender can cause this with a charset declaration. Found while working on TASK-172 with a synthetic message; the behavior is older.

Cause: the response cannot be encoded as UTF-8, and _decode_body returns the surrogate unchanged.

Recommendation: replace surrogates with U+FFFD in _decode_body, so display and indexing share the result.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A synthetic UTF-7 message with an unpaired surrogate is displayed with its readable text
- [ ] #2 The same message is indexed with its readable text
<!-- AC:END -->
