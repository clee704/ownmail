---
id: TASK-195
title: Stop skipping mail in IMAP scans and imports
status: Done
assignee: []
created_date: '2026-12-23 22:10'
updated_date: '2026-12-23 22:10'
labels:
  - bug
dependencies: []
priority: high
ordinal: 168000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An IMAP scan asked the server for the highest UID after it had listed the folder. Mail that arrived in between was recorded as seen and never downloaded. A Message-ID alone also decided whether two messages were the same, so a second message that reused a Message-ID was skipped. Both were reproduced with a fake server.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Mail that arrives while a scan or its download runs is listed by the next run
- [x] #2 A folder that a full scan cannot open or search is listed in full by the next run
- [x] #3 Two different messages with the same Message-ID are both archived, by scan and by import
- [x] #4 Copies of one message that differ only in headers added by a server or an export tool still count as one within a scan, and in every import
- [x] #5 Provider IDs of messages that are already archived do not change
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
A scan records the highest UID that it listed. An IMAP scan compares From, To, Cc, Date, Subject, Content-Type, Content-Transfer-Encoding and the body size, because it has not downloaded the body yet. Two messages that are equal in all of these still count as one there. Import compares the same headers and the body itself. When the answer is unknown, both copies are kept. As before, copies that arrive in separate downloads are both archived when their headers differ. Messages that an earlier version skipped are not found by an ordinary run, because their UIDs are below the saved position. `ownmail download --since DATE` lists them again; that was not tried against a real server.
<!-- SECTION:NOTES:END -->
