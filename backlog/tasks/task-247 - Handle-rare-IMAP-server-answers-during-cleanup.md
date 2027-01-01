---
id: TASK-247
title: Handle rare IMAP server answers during cleanup
status: To Do
assignee: []
created_date: '2027-01-01 01:37'
updated_date: '2027-01-01 04:18'
labels:
  - imap
  - cleanup
dependencies: []
priority: medium
ordinal: 217000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Findings from the reviews of TASK-246 and TASK-250. All existed before TASK-250, and nearly all need a server that behaves unusually. None was seen on a real server.

- A server can announce a new UIDVALIDITY while a folder is open, although RFC 9051 has it sent when the folder is opened. If it also gives the UID to another message before STORE or EXPUNGE, cleanup would change that message. Cleanup checks the UIDVALIDITY when it opens the folder and again after the move, but not directly before these commands.
- A server can send the UID and FLAGS after the BODY[] literal. The parser for full messages refuses this order, so the message stays held although the answer is valid. The parser for headers accepts a UID after the literal.
- While cleanup checks the flags for the last time, a server can report on its own that the message became a draft. Cleanup looks only at the answer to its own command.
- If a folder does not say whether it keeps the Draft flag, cleanup searches all its messages for drafts. It does not check that the search result is complete, so a linked draft could be missed. The search for moved messages compares the result with the message count of the folder.
- An ordinary download looks for the UID only before the contents. If the server sends it after them, the message is reported as missing on each run.
- An ordinary download trusts a search result that came with a warning. If the result lacks a message with a lower UID than another one in it, later downloads never ask for that message.
- A search sends the UIDs of all messages in one line, and imaplib cannot read past a line of more than 1,000,000 bytes. A folder with about 125,000 messages can reach that, and then a download, a search for drafts or the check of a large Inbox fails. Only the listing that cleanup uses to skip mail that is gone avoids this (TASK-250). A higher limit alone is not enough, because results that are refused now would then be trusted without a check that they are complete.
- prepare-cleanup lists the headers of all folders once per run. If a folder was out of reach then and returns, a message in it can be confirmed at an identical copy in another folder. A message that was downloaded and moved after this list is reported as ready; the next run finds it. This needs no unusual server.
- Cleanup does not notice a warning that comes when it opens Inbox or Drafts, and neither does prepare-cleanup for the folders that it searches. If the message count is too low as well, a linked message could be missed.
- In Gmail over IMAP, cleanup holds messages if All Mail has the size of one of Gmail's folder size limits, except if it had the same size or one message more when it was last opened. These exceptions are for messages that cleanup moved, but cleanup also applies them if it moved nothing. If someone turns on the limit at that moment, a message of the conversation can be hidden from the check.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Cleanup changes nothing in a folder that announced a new UIDVALIDITY after it was opened
- [x] #2 A full message whose UID or FLAGS follow the contents is read, and an answer with parts of two messages is still refused
- [ ] #3 A message that becomes a draft during the last flag check is not moved
- [ ] #4 An incomplete search for drafts holds the message
- [ ] #5 An ordinary download saves a message whose UID follows the contents
- [ ] #6 A download does not move its position past messages that a search result with a warning can lack
- [ ] #7 A folder whose search result is longer than imaplib accepts is downloaded and searched for drafts completely
- [ ] #8 prepare-cleanup does not use a list of headers that is older than the return of a folder or than the message
- [ ] #9 Cleanup and prepare-cleanup treat a folder as not read if the server gave a warning on opening it
- [ ] #10 In Gmail over IMAP, a drop of All Mail to a folder size limit is accepted only after a move by cleanup itself
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Criterion 2 was settled in TASK-249, which needed the size of a message also when it follows the contents.
<!-- SECTION:NOTES:END -->
