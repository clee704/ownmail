---
id: TASK-245
title: Handle server warnings and leftover flag updates in the live IMAP view
status: Done
assignee: []
created_date: '2026-12-31 23:04'
updated_date: '2027-01-02 04:45'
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
- [x] #1 A live lookup that gets a warning and no result does not remove a cached message or drop a pending capture
- [x] #2 A nearly full account that warns on every search can still download
- [x] #3 A flag update that arrives during a search does not make the next metadata read of that message fail
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
**Rule:** a message that a warned search does not find is unconfirmed, also when the search found others. read_messages reports an error for it instead of absence. A warned lookup of pending captures reads what it found and then marks the listing incomplete, which keeps the saved state for the next run. Other messages are still downloaded.

**Cost:** while an account warns on every search, mail that left Inbox stays in the Active view and the refresh stays incomplete. docs/archive.md says so.

**Gmail Scheduled folder:** a warned search for a cached scheduled message could make it look finished, so that it was archived and left the cache. ownmail now lists the whole folder and accepts the list if it has as many messages as the folder. Otherwise the message is an error.

**Flag updates:** the live listing drops them between its searches and the FETCH. Cleanup's read of a whole folder keeps them on purpose, so it still holds the message. Body reads already ignored them (TASK-240).

**Cleanup:** every change turns absence or a state into an error, or finds more members of Scheduled. No message becomes movable that was held before.

**Not covered:** if a warned search for new mail finds a later message and misses an earlier one, the saved position moves past the missed one. Tested with fake connections only.
<!-- SECTION:NOTES:END -->
