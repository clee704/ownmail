---
id: TASK-287
title: Accept readable folder names in active_exclude_folders
status: To Do
assignee: []
created_date: '2027-01-02 07:05'
labels:
  - imap
dependencies: []
priority: low
type: bug
ordinal: 255000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in TASK-245. IMAP servers send folder names with letters outside ASCII in an encoded form (modified UTF-7). ownmail shows and stores the readable name as a label, but active_exclude_folders is compared with the encoded name. A user who writes the name that ownmail shows gets an incomplete Active scan because the folder counts as unknown.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 active_exclude_folders accepts the name that ownmail shows
- [ ] #2 The encoded name still works
<!-- AC:END -->
