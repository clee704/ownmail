---
id: TASK-200
title: Print control characters from mail as text
status: Done
assignee: []
created_date: '2026-12-23 22:10'
updated_date: '2026-12-23 22:10'
labels:
  - bug
  - security
dependencies: []
priority: medium
ordinal: 173000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Subjects, addresses, snippets, file names, folder names and server errors were printed as they came. A crafted message could move the cursor, rewrite earlier lines or set the clipboard in some terminals.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Text from mail or a server is printed with each control character replaced
- [x] #2 Line breaks and tabs in one-line fields become spaces
- [x] #3 JSON output is unchanged
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
One helper, printable() in ownmail/terminal.py, is used by the search, read, import, scan and download messages and by the IMAP folder scan. The sign-in message in the Gmail provider was left alone because the OAuth flow needs sign-off.
<!-- SECTION:NOTES:END -->
