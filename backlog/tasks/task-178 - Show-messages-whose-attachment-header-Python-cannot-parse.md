---
id: TASK-178
title: Show messages whose attachment header Python cannot parse
status: Done
assignee: []
created_date: '2026-12-22 13:33'
updated_date: '2026-12-22 14:07'
labels:
  - parser
dependencies: []
priority: low
ordinal: 151000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The message page and the JSON output fail when an attachment name decodes to a surrogate outside U+DC80 to U+DCFF, for example filename*=utf-7''a+2AA-b.txt. The index leaves the name out, and an attached message with such a header is missing from the page. Found while working on TASK-175 with synthetic messages; the behavior is older.

Cause: Python's header parser raises UnicodeEncodeError while reading Content-Disposition or Content-Type, so get_content_disposition() raises in is_attachment, before the replacement that TASK-175 added.

Recommendation: give the five message_from_* calls that use email.policy.default one shared policy whose header factory catches this error.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A synthetic message with such an attachment name is displayed, indexed and returned as JSON with its body and attachment
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. List the attachment headers that make Python's parser raise, and where each output fails.
2. Add failing tests for the message page, download, index, JSON output and attached messages.
3. Share one policy whose header factory falls back when parsing fails.
4. Compare parse results and time for ordinary messages before and after.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
MESSAGE_POLICY in parser.py is now the one policy for every message read for display or indexing. When the header parser raises, its header factory returns the raw header text, and the existing file name and header decoders continue from there. A header that Python can parse is returned unchanged.

Two related failures with the same symptom are also fixed:
- A name in a charset such as idna, whose codec refuses to replace errors, now becomes "attachment".
- An attached message whose header mixes raw 8-bit bytes with such text still failed, because writing the message for download parsed the header again. It is now written with its original bytes. Other attached messages with raw 8-bit headers also download unchanged; those bytes used to be replaced.

tests/test_surrogates.py checks search, the message page, the print page, the download and the JSON output for a name in Content-Disposition, an encoded word, an inline part and Content-Type, each also inside an attached message. PDF export uses the same document as the print page. Undoing any part of the fix fails a test.

The fixtures and 3,000 generated messages were compared before and after. Where Python parses every header, the results are the same except for the size of attached messages with raw 8-bit headers. The factory adds no measurable time per header, and parsing times before and after overlap.

Mail that is already indexed gets the missing text and file names after ownmail rebuild --force. The message page needs no rebuild.

Not fixed here: a charset name that holds a null character (TASK-180).
<!-- SECTION:NOTES:END -->
