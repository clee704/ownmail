---
id: TASK-218
title: Treat a message that is one attached file as an attachment
status: Done
assignee: []
created_date: '2026-12-26 09:17'
updated_date: '2026-12-27 00:07'
labels:
  - search
  - parser
dependencies:
  - TASK-207
priority: low
ordinal: 189000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A message whose only content is one file, such as a PDF sent without a text part, is indexed without an attachment name, and its raw bytes become the snippet. Reproduced with a synthetic single-part application/pdf message: 'attachments' is empty and the snippet starts with '%PDF-1.4'. attachment: and has:attachment therefore miss it. Do this after TASK-207, which reads attachment contents in the same code.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A single-part message with a file name or a non-text type is found by has:attachment and attachment:
- [x] #2 Its snippet holds no binary content
- [x] #3 Single-part text and HTML messages read as before
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
- `is_lone_file` recognizes a message that is one named part or one part that is not text. The index, the web reader, the PDF export and `ownmail read` use it. Without a name the file is called "attachment", as in multipart mail, so `attachment:pdf` finds only a file with such a name.
- `is_lone_binary_file` keeps contents that are not readable out of the snippet, the indexed body and the web reader. It goes by the contents, because senders label text as application/octet-stream: readable text stays message text and searchable, also when the type is not text.
- Before, the web reader showed the bytes of a lone PDF as text. A lone file without a name was not listed, so it could not be opened. Now the reader lists the file with its open and download links. `ownmail read` returns an empty body and the name in `attachment_names`.
- Every way of indexing calls `EmailParser.parse_file`, so no other place needed a change. A test covers download, import, scan, both rebuilds, live sync and the Active cache.
- Existing mail needs one `ownmail rebuild`, which index format 5 (TASK-217) asks for.
- Known limit: a forwarded message whose only content is a file without a name is not listed.
<!-- SECTION:NOTES:END -->
