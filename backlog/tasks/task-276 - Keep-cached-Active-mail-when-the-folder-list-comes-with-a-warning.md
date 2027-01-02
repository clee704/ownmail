---
id: TASK-276
title: Keep cached Active mail when the folder list comes with a warning
status: To Do
assignee: []
created_date: '2027-01-02 04:57'
labels:
  - imap
  - active
dependencies: []
priority: low
type: bug
ordinal: 244000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in TASK-245 by reading the code; not reproduced.

The live view reads the list of folders and does not check whether the server added a warning to it. If such a list lacks a folder, the cached messages of that folder look gone and can be dropped from the Active view. TASK-245 covers the same case for searches.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 If the folder list comes with a warning, the live view drops no cached message and no pending capture of a folder that the list lacks
- [ ] #2 The refresh is reported as incomplete, and mail in the listed folders still downloads
<!-- AC:END -->
