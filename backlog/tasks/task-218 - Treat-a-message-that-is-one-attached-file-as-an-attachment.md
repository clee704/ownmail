---
id: TASK-218
title: Treat a message that is one attached file as an attachment
status: Done
assignee: []
created_date: '2026-12-26 09:17'
updated_date: '2026-12-27 00:53'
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
- `read_lone_file` in parser.py decides whether a message of one part is a body, a readable file or a binary file. The index, the web reader, the PDF export, `ownmail read` and MCP use it, so they agree. Ordinary text and HTML mail reads as before.
- A part is a file if it has a name or an attachment disposition, or if its contents are not readable. Names that only `extract_attachment_filename` can recover count. Without a name the file is called "attachment", as in multipart mail, so `attachment:pdf` finds only a file with such a name.
- Readable text is the message body, also if the sender declared it as unknown data. A message declared as an image, sound or video always counts as a file. With a name it also counts as an attachment. `ownmail read` and MCP return the text in both cases, because search and the web reader show it. Before, they returned an empty body for a text file.
- Contents are not readable if they are an image, sound, video, PDF, Office or ZIP file, or base64 or uuencoded data that Python returned undecoded. For the rest, the decoded text that the body would show decides: over 3% control characters in its first or its last 4000 characters mean a binary file. Form feed, end of file, escape and the separators \x1c to \x1f do not count, because text files use them. Compressed data has about 9%, so the 30% limit of the charset selection would not find it. Three such characters are always allowed. U+FFFD does not count, because a text whose characters were lost earlier must stay readable.
- Text with spaces between its words is not taken for undecoded base64, so plain text with a wrong transfer encoding stays readable. The same holds for uuencode without its `begin` line.
- A PDF sent as text is recognized by its header and an object that starts a line, so text that only mentions them in a sentence stays text.
- XHTML, and a file named .html with a general type, is read as HTML everywhere. The reader sanitizes it in the same way as text/html. Limit: the browser reads it as HTML, where `<title/>` does not close the element.
- Before, the web reader showed the bytes of a lone PDF as text. Now it lists the file with its open and download links. `ownmail read` returns an empty body for it and its name in `attachment_names`.
- Every way of indexing calls `EmailParser.parse_file`. A test covers download, import, scan, both rebuilds, live sync and the Active cache.
- Existing archived mail needs one `ownmail rebuild`, which index format 5 (TASK-217) asks for.
- Known limits: a forwarded message whose only content is a file without a name is not listed. A binary file of about 100 bytes or less can pass as text, and so can a small image that is mostly readable metadata, if it is declared as unknown data. UTF-16 text with a name but without a byte order mark or a declared charset counts as binary. An unnamed text or untyped part with base64 that cannot be decoded, or with binary contents, is still read as text, as before.
<!-- SECTION:NOTES:END -->
