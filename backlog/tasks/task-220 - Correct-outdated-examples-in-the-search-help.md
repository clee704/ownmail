---
id: TASK-220
title: Correct outdated examples in the search help
status: Done
assignee: []
created_date: '2026-12-26 09:17'
updated_date: '2026-12-27 00:05'
labels:
  - docs
  - web
dependencies: []
priority: low
ordinal: 191000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The help page shows label:IMPORTANT as an example, but new downloads leave that label out, so the example finds nothing on a new archive. attachment:pdf is described as finding PDF attachments, although it matches the word pdf in file names.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Every example on the help page works on a newly downloaded archive
- [x] #2 The attachment: example describes what it matches
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Checked every example on the help page and in the search section of the README. Besides label:IMPORTANT, three more examples had nothing to match on a new archive: label:INBOX, because downloads leave Inbox mail on the server; -label:promotions, because Gmail names that label CATEGORY_PROMOTIONS; and -role:spam. They now use labels a reader may have, and role:sent. The attachment: rows say that the filter matches words in file names, and from:alice says that it matches the address too. role:spam and role:trash stay in the table of roles, with a note that new downloads skip both folders. The README examples were correct. A new test runs every example on both pages against an archive with only the labels that a new download saves, and checks that each Gmail operator in the help is an error. It does not check descriptions, or Active mail for role:inbox, role:drafts and is:active. A change to README.md alone does not select this test locally; CI runs it.
<!-- SECTION:NOTES:END -->
