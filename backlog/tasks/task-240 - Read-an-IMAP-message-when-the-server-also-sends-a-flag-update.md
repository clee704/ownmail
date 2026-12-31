---
id: TASK-240
title: Read an IMAP message when the server also sends a flag update
status: Done
assignee: []
created_date: '2026-12-31 05:42'
updated_date: '2026-12-31 20:58'
labels:
  - imap
  - downloads
dependencies: []
priority: low
type: bug
ordinal: 210000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An IMAP server can report a flag change in any response, for example "* 5 FETCH (FLAGS (\Seen))" when another mail program marks a message as read. imaplib keeps such a line in untagged_responses until the next SELECT, because it clears only OK, NO and BAD between commands. The next body FETCH returns it together with the requested rows.

_fetch_many in ownmail/providers/live_imap.py then raises "IMAP literal framing is incomplete". The affected messages are not saved or confirmed in that run. No wrong contents are accepted, and a later run reads them.

Reproduced through read_saved_messages with a fake connection. It is not confirmed on a real server. Found in the TASK-236 review; the behavior is older than that task.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A FETCH row that has flags and no contents does not make the read of another message fail
- [x] #2 A response with a missing, repeated or cut-off body for a requested message still fails
- [x] #3 Tests cover an update for a requested message and one for another message, in downloads and prepare-cleanup
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
live_imap._fetch_many skips a FETCH row that has only flags, or only flags and the UID of a message that was not requested. The flags in it are not used: every read is an observation, and cleanup reads the flags again before a move. The older download path and the header reads of cleanup already ignored such rows. Tested with fake connections only.
<!-- SECTION:NOTES:END -->
