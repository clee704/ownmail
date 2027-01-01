---
id: TASK-250
title: Skip messages that are gone from the server without asking for each one
status: To Do
assignee: []
created_date: '2027-01-01 06:58'
labels:
  - imap
  - cleanup
dependencies: []
priority: medium
type: enhancement
ordinal: 220000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the cleanup runs of TASK-236 and TASK-246. Cleanup keeps no list of what it has moved, so every run checks all archived messages again. For a message that an earlier run moved, an IMAP source sends three requests (LIST, EXAMINE and UID SEARCH) to learn that it is absent.

Measured on a real account with the released version: about half a second for each of these messages, so about 9 minutes for every 1,000. After the first full run nearly all the time of a preview goes to messages that are gone. A large run that is interrupted pays this for everything that it has already moved before it continues.

One listing of the UIDs in each folder would answer the same question for all its messages. It may only be used to skip a message that is absent. A message that is listed still needs every check that it gets today, right before the move.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A run over messages that are mostly gone needs a number of requests that depends on the folders and the messages still there
- [ ] #2 A message is skipped only if its folder was listed completely, without a server warning and with the same UIDVALIDITY
- [ ] #3 Skipped messages are still reported as held because the server copy is absent
- [ ] #4 Every message that is moved gets the same checks as before
<!-- AC:END -->
