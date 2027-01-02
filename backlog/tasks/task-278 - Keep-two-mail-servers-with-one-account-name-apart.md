---
id: TASK-278
title: Keep two mail servers with one account name apart
status: To Do
assignee: []
created_date: '2027-01-02 05:42'
labels: []
dependencies: []
priority: medium
ordinal: 246000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Two IMAP sources can use the same account name on different servers. The archive stores the download position and the IDs of downloaded messages by account, and an ID is made of the folder and its UID. If the same folder has the same UIDVALIDITY on both servers, mail of the second server is skipped without a message. Found in the review of TASK-261 by reading the code. Separate positions alone do not fix it, because the message IDs collide too. A fix changes what ownmail.db stores, so it needs sign-off.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Two sources with one account name on different servers download all mail of both, also with the same UIDVALIDITY and UIDs
- [ ] #2 An existing archive keeps its positions and does not download its mail again
- [ ] #3 docs/setup.md no longer asks for a separate archive in this case
<!-- AC:END -->
