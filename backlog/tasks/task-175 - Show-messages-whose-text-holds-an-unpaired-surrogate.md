---
id: TASK-175
title: Show messages whose text holds an unpaired surrogate
status: Done
assignee: []
created_date: '2026-12-22 13:10'
updated_date: '2026-12-22 13:34'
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
- [x] #1 A synthetic UTF-7 message with an unpaired surrogate is displayed with its readable text
- [x] #2 The same message is indexed with its readable text
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add failing tests for the body, subject, sender, recipients and file names in the message page, the index, the JSON output and the print and PDF document.
2. Replace surrogates where decoded text leaves the shared decoders: the body, header values and attachment names.
3. File what Python's own header parser rejects.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
replace_surrogates in parser.py turns an unpaired surrogate into U+FFFD, and a pair into its character. It runs where decoded text leaves the shared decoders: _try_decode for bodies, _sanitize_header for the indexed and JSON headers and file names, extract_attachment_filename for the page and downloads, and decode_header for display and attached messages.

The effect was wider than reported: SQLite cannot store a surrogate either, so importing such a message failed and it was missing from the index.

A subject, sender or recipient that Python's header parser rejects was stored as its encoded form. _safe_get_header now decodes it.

tests/test_surrogates.py imports a synthetic UTF-7 message and checks search, the message page, the print page, the download and the JSON output. PDF export builds the same document as the print page. Removing any one of the replacements fails a test. The Korean, Russian, Chinese and Japanese comparison of TASK-177 gave identical results before and after this change.

Not fixed here: attachment names that Python's header parser rejects (TASK-178) and raw 8-bit bytes in Message-ID or Date (TASK-179).
<!-- SECTION:NOTES:END -->
