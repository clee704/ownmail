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
For each message, cleanup first asks the provider whether the message is known to be gone. An IMAP source answers from one complete listing of each folder (EXAMINE and UID SEARCH ALL), which it keeps for the run. This is safe to keep: a message that left a folder never returns with the same UID under the same UIDVALIDITY. prepare-cleanup already used these listings (TASK-246), and Gmail over IMAP now uses them too. The Gmail API still asks for each message.

A message is looked up alone, as before, in these cases:

- The listing was refused, came with a warning (on opening the folder or on the search), or has fewer UIDs than the folder has messages.
- The folder was rebuilt.
- The listing could be longer than 990,000 bytes. A search sends all UIDs in one line, and imaplib cannot read past a line of more than 1,000,000 bytes. The size is computed from the message count and UIDNEXT before the search. Without UIDNEXT, every UID counts as 10 digits.
- A Gmail folder has exactly as many messages as one of Gmail's folder size limits, because the limit can then hide messages.

prepare-cleanup reports every folder that could not be listed. Except for Gmail, Inbox and Drafts are listed by the same function, so a warning on opening one of them now holds the message too.

Mail can be downloaded while cleanup runs, so a folder is listed again for a message at or above UIDNEXT of the last listing. If the server sends no UIDNEXT, the highest UID that was asked for takes its place.

If a folder is not in the latest folder list, a fresh list without a warning has to confirm that, at most every 10 seconds for each folder. The names from the start of the run are not enough, because a folder can be created, renamed or restored during the run. A folder that returns within these 10 seconds can still count as gone, and cleanup then holds its messages for this run.

A higher line limit for imaplib was tried and removed. Downloads and the search for drafts would then also accept long results, and they do not check that a result is complete. That is in TASK-247 now, with two limits of prepare-cleanup that existed before.

An answer from the listing can only hold a message, so every message that is moved passes the same checks as before.

Checked read-only on three real IMAP accounts: one EXAMINE and one UID SEARCH per folder, at most 5 seconds per account. Every message that the listing showed as gone was also absent in a UID FETCH over a second connection, and no other message was.
<!-- SECTION:NOTES:END -->
