---
id: TASK-284
title: Show the Trash page when a file name is not UTF-8
status: To Do
assignee: []
created_date: '2027-01-02 06:30'
labels:
  - trash
dependencies: []
priority: low
ordinal: 252000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in TASK-254 by reading the code; not reproduced. Some file systems allow a file name that is not valid UTF-8. SQLite refuses to return such a name as text, so the list of messages in Trash fails as a whole, both on the Trash page and in ownmail trash. Permanent deletion already reads the IDs alone and skips such a message.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The Trash page and ownmail trash list the other messages when one file name is not valid UTF-8
- [ ] #2 The message with that name is listed too, or reported
<!-- AC:END -->
