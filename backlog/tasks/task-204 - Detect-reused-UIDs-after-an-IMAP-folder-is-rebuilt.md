---
id: TASK-204
title: Detect reused UIDs after an IMAP folder is rebuilt
status: To Do
assignee: []
created_date: '2026-12-23 22:50'
updated_date: '2026-12-23 22:50'
labels:
  - bug
dependencies: []
priority: medium
ordinal: 177000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The archive identifies an IMAP message by folder and UID. When a server rebuilds a folder, it changes UIDVALIDITY and can give the UID of an archived message to a different one. The rescan then takes the new message for the archived one, skips it, and stores a position past it. Found in the review of TASK-195 and reproduced with a fake server.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 After UIDVALIDITY changes, a message that has the UID of an archived message with other contents is archived
- [ ] #2 A message that is already archived is not archived again under its new UID
- [ ] #3 Provider IDs of messages that are already archived do not change
<!-- AC:END -->
