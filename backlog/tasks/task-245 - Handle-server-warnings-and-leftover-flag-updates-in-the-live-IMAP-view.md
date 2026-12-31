---
id: TASK-245
title: Handle server warnings and leftover flag updates in the live IMAP view
status: To Do
assignee: []
created_date: '2026-12-31 23:04'
labels:
  - imap
  - downloads
dependencies: []
priority: low
type: bug
ordinal: 215000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Two cases in ownmail/providers/live_imap.py, found in the review of the iCloud fix in TASK-236. Both are older than that fix. They were found by reading the code and are not reproduced. Neither can make cleanup move a message.

- _uids refuses a search result that comes with an untagged NO only when complete=True. The live view and downloads do not ask for that. If the server says that it could not search every message, _pending_uids can leave out a message that still waits for its capture, and a cached Active message can be taken for absent and leave the cache until a later refresh finds it. TASK-236 kept this on purpose, because a server can also send NO for another reason, such as a nearly full account. A warning together with an empty result may deserve a stricter rule.
- A flag update that arrives during a search stays in imaplib until the next FETCH. If that FETCH asks for UID and FLAGS of the same message, the two rows look like a duplicate, and the message fails until the next refresh. Cleanup is affected only when it reads a whole folder, and then it holds the message. TASK-240 handled other forms of this. Dropping leftover FETCH data before each request in _fetch_many could be enough.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A live lookup that gets a warning and no result does not remove a cached message or drop a pending capture
- [ ] #2 A nearly full account that warns on every search can still download
- [ ] #3 A flag update that arrives during a search does not make the next metadata read of that message fail
<!-- AC:END -->
