---
id: TASK-180
title: Read messages whose charset name holds a null character
status: Done
assignee: []
created_date: '2026-12-22 14:04'
updated_date: '2026-12-22 14:19'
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
- [x] #1 A synthetic message whose body declares such a charset is displayed, indexed and returned as JSON with its body
- [x] #2 An attachment name in such a charset does not make the message page fail
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add failing tests with synthetic messages for names Python rejects: null and control characters, long and non-ASCII names, and codecs that are not text encodings.
2. Add one module that decodes with a charset name from a message and treats every rejected name as unknown; use it in all body, header and attachment name decoders.
3. Cover the charset names Python itself decodes with in RFC 2231 parameters.
4. Run the full suite and check that the tests fail without the change.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
ownmail/charsets.py is now the one place that uses a charset name from a message. decode_bytes and codec_name return None for every name Python rejects: an unknown name, a null character, a codec that is not a text encoding, and codecs such as idna and undefined that raise a plain UnicodeError. Body, header, raw header and attachment name decoders use it and go on to their next charset.

Python itself decodes RFC 2231 parameters, including the boundary, and handles only LookupError. Messages read with MESSAGE_POLICY now return such a parameter as plain text. A boundary with such a charset name also stopped import, scan and Active mail capture of the message, and lost its Gmail labels over IMAP. Those steps read only headers, so they now parse only headers.

Text attachments that declare a non-text codec such as base64_codec are served as UTF-8 instead of sending that name to the browser.

tests/test_unknown_charset.py covers search, the message page, JSON output, attachment names, import, scan and capture. Undoing any part of the fix fails a test.

Mail that is already indexed gets the missing text after ownmail rebuild --force. The message page needs no rebuild.
<!-- SECTION:NOTES:END -->
