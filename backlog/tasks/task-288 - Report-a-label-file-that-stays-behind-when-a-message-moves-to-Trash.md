---
id: TASK-288
title: Report a label file that stays behind when a message moves to Trash
status: To Do
assignee: []
created_date: '2027-01-02 07:05'
labels:
  - trash
dependencies: []
priority: low
type: bug
ordinal: 256000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in TASK-254 by reading the code; not reproduced. A move to Trash or back commits the index entry and the message file first, and then renames the label file. If that rename fails, for example because the disk has an error, the command says that nothing changed, although the message has moved and its label file is still at the old place.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 If the label file cannot move, the message and its index entry stay or go back, or the error says what moved
- [ ] #2 A later run finds the labels again
<!-- AC:END -->
