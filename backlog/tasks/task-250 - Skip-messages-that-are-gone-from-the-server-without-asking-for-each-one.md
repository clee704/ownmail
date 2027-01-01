---
id: TASK-250
title: Skip messages that are gone from the server without asking for each one
status: Done
assignee: []
created_date: '2027-01-01 06:58'
updated_date: '2027-01-01 16:51'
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
- [x] #1 A run over messages that are mostly gone needs a number of requests that depends on the folders and the messages still there
- [x] #2 A message is skipped only if its folder was listed completely, without a server warning and with the same UIDVALIDITY
- [x] #3 Skipped messages are still reported as held because the server copy is absent
- [x] #4 Every message that is moved gets the same checks as before
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
For each message, cleanup first asks the provider whether the message is known to be gone (`is_absent`). An IMAP source answers from a listing of the folder (EXAMINE and UID SEARCH), which it makes again after a minute. An older listing is still right, because a message that left a folder never returns with the same UID under the same UIDVALIDITY. Asking again keeps the connection open while cleanup checks its own copies of many messages that are gone. Gmail over IMAP works the same way. The Gmail API still asks for each message.

A message is looked up alone, as before, in these cases:

- The listing was refused, came with a warning or an alert (on opening the folder or on the search), or has fewer UIDs than the folder has messages.
- The folder was rebuilt or is gone.
- The message has a UID at or above the UIDNEXT of the listing, so it can have arrived later. Mail can be downloaded while cleanup runs.
- The server did not send UIDNEXT.
- The listing could be longer than 990,000 bytes, which takes at least 90,000 messages. A search sends all UIDs in one line, and imaplib loses the connection on a line of more than 1,000,000 bytes. The size is computed from the message count and UIDNEXT before the search, and the search leaves out mail that arrives in between.
- A Gmail folder has exactly as many messages as one of Gmail's folder size limits, because the limit can then hide messages.

The listing can only make cleanup hold a message. Every message that is moved passes the same checks as before. Ordinary folders are still searched for new drafts at most every five minutes, and a run now handles more messages in that time.

prepare-cleanup has a similar method, `has_left` (TASK-246), and earlier versions of this change used it for both commands. The reviews showed that they need opposite answers in case of doubt. In cleanup, a message that is wrongly taken for gone is only held. In prepare-cleanup it can confirm another copy, which cleanup could then move. `has_left` and the check of Inbox and Drafts are therefore unchanged. Problems that the reviews found in them are in TASK-247.

Checked read-only on three real IMAP accounts: one EXAMINE and one UID SEARCH per folder for all its messages, at most 6 seconds per account. Every message that the listing showed as gone was also absent in a UID FETCH over a second connection, and no other message was.
<!-- SECTION:NOTES:END -->
