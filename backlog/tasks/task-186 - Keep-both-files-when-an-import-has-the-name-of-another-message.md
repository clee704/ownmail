---
id: TASK-186
title: Keep both files when an import has the name of another message
status: To Do
assignee: []
created_date: '2026-12-23 08:01'
labels:
  - bug
dependencies: []
priority: high
ordinal: 159000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The name of an imported file comes from the message's Message-ID and date, and all accounts share one folder. If two accounts import different copies of one message, such as a mailing list post with other Received lines, the second file replaces the first. Both entries then name one file, and with --move the first copy is gone. This needs no concurrency and was reproduced on master.

The same write can replace a file that a restore from Trash has just put back, and a restore can replace a file that an import writes after the restore has checked that the name is free (found in the third review of TASK-185).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Importing a different copy of a message for another account keeps both files, and each entry names its own
- [ ] #2 Neither an import nor a move to or from Trash replaces a file that appeared after its check
- [ ] #3 Importing or downloading a message again after an interrupted run still works and leaves no extra copy
<!-- AC:END -->
