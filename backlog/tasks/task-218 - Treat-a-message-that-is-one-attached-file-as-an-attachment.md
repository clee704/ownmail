---
id: TASK-218
title: Treat a message that is one attached file as an attachment
status: To Do
assignee: []
created_date: '2026-12-26 09:17'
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
- [ ] #1 A single-part message with a file name or a non-text type is found by has:attachment and attachment:
- [ ] #2 Its snippet holds no binary content
- [ ] #3 Single-part text and HTML messages read as before
<!-- AC:END -->
