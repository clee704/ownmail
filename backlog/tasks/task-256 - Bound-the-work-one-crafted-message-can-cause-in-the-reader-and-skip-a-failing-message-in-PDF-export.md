---
id: TASK-256
title: >-
  Bound the work one crafted message can cause in the reader, and skip a failing
  message in PDF export
status: Done
assignee: []
created_date: '2027-01-01 17:47'
updated_date: '2027-01-02 05:02'
labels:
  - security
  - web
  - export
dependencies: []
priority: low
type: bug
ordinal: 224000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the security audit of 2027-01-01 (content F1, F2, F3, F4, F7). A sender can make one message expensive or impossible to open. Nothing is disclosed; the cost is availability.

- Sanitizer time. Three patterns are quadratic (`ownmail/sanitizer/worker.js:99`, `ownmail/sanitizer/worker.js:843-844`), and so is deep nesting. Measured: `<div>` nested 5,000 deep (25 KB) took 12 s, and a style value with 60,000 spaces (60 KB) took 4.6 s, against a limit of 5 s (`ownmail/sanitizer/__init__.py:172`). The sanitizer holds one lock while it waits and restarts its worker, so every other HTML render waits. The message is then shown as escaped source.
- Deep MIME nesting. About 1,200 nested parts (38 KB) raise `RecursionError` in the standard parser at `ownmail/web.py:1263-1264`, `ownmail/web.py:1396` and `ownmail/message_render.py:45`. The reader answers with HTTP 500. `MAX_MIME_DEPTH` (`ownmail/message_content.py:111`) is never reached.
- Many parts. A 1.8 MB message with 50,000 empty parts took about 27 s for each opening. No limit on parts exists.
- PDF export. `render_message_document` is called outside the `try` that skips unreadable sources (`ownmail/pdf_export.py:151-158`). One message that fails to render (`ownmail/message_render.py:61-62`) ends the whole export, and the error does not name it. That conflicts with the invariant to skip and report.
- A sanitizer reply without `html` falls back to the raw input (`ownmail/sanitizer/__init__.py:500`). The worker always sends `html` today.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The inputs that the audit timed either finish within the sanitizer limit or are shown as text without delaying other renders
- [x] #2 A message nested 1,200 MIME levels deep opens in the reader and on the Print page as a flat view, without an HTTP 500
- [x] #3 Parsing stops after a fixed number of parts, and the page says that parts were left out
- [x] #4 PDF export skips a message that fails to render, reports its ID, and exports the others
- [x] #5 A sanitizer reply without a text `html` field counts as a failure and gives escaped text
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Limits and why:
- HTML: 2,000 nested levels (`MAX_HTML_DEPTH` in `worker.js`). jsdom builds its tree in time quadratic in the depth, which ownmail cannot fix. By the audit's timing (12 s at 5,000 levels), 2,000 take about 2 s. Browsers flatten HTML past 512 levels, but mail with many unclosed tags can nest further and still be readable, so the limit is higher. The worker checks the depth with jsdom's own parser, parse5, which stops at the limit within milliseconds. The worker keeps running, and the message is shown as escaped source, as after any other sanitizer failure.
- MIME parts: 1,000 (`MAX_MIME_PARTS`). Python's parser stops there. 50,000 empty parts now parse in about 0.03 s.
- MIME depth: 100 (`MAX_PARSED_DEPTH`). A container at that depth stays an opaque file, so the source of an attached message remains complete and its size is always known. The reader still shows 32 levels (`MAX_MIME_DEPTH`).
- The reader, the Print page and PDF export show one sentence: the message has too many parts or nests them too deeply, and some were left out. `render_eml_content` returns this as `has_omitted_parts`.

Every path that reads a message for display, MCP or indexing uses `parse_message`. Search therefore covers only the first 1,000 parts of a message. MCP read returns the text it found and does not say that parts were left out. An attached message in which parsing stopped downloads incomplete; the original .eml has all of it.

PDF export still stops if the sanitizer is unavailable, because no HTML message could be exported. One message that makes Chromium itself fail also still ends the export.

HTML that is slow for another reason still holds the sanitizer until its 5 s limit.

Two existing tests changed because they asserted the old behavior: an attachment nested 600 levels has a known size now, and a message that fails sanitization is skipped and reported instead of ending the export.
<!-- SECTION:NOTES:END -->
