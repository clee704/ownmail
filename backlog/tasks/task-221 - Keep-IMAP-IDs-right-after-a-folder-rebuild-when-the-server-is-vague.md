---
id: TASK-221
title: Keep IMAP IDs right after a folder rebuild when the server is vague
status: To Do
assignee: []
created_date: '2026-12-26 09:17'
labels:
  - imap
dependencies: []
priority: medium
ordinal: 192000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the TASK-204 review by reading the code. After an IMAP folder is rebuilt, sync-check compares the new IDs with the old ones in the archive and lists archived messages as missing. A server that leaves out UIDVALIDITY on the run after a rebuild gets short IDs again, so new mail with a reused UID looks archived and is skipped. The second case is older than TASK-204.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 sync-check does not report an archived message as missing only because its folder was rebuilt
- [ ] #2 New mail is downloaded when a rebuilt folder reports no UIDVALIDITY, or the run says that it could not check
- [ ] #3 Tests cover both cases with a fake server
<!-- AC:END -->
