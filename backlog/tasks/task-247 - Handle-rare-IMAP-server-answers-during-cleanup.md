---
id: TASK-247
title: Handle rare IMAP server answers during cleanup
status: To Do
assignee: []
created_date: '2027-01-01 01:37'
labels:
  - imap
  - cleanup
dependencies: []
priority: medium
ordinal: 217000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Findings from the reviews of TASK-246. All existed before it, all need a server that behaves unusually, and none was seen on a real server.

- A server can announce a new UIDVALIDITY while a folder is open, although RFC 9051 has it sent when the folder is opened. If it also gives the UID to another message before STORE or EXPUNGE, cleanup would change that message. Cleanup checks the UIDVALIDITY when it opens the folder and again after the move, but not directly before these commands.
- A server can send the UID and FLAGS after the BODY[] literal. The parser for full messages refuses this order, so the message stays held although the answer is valid. The parser for headers accepts a UID after the literal.
- A server can answer the FETCH of a full message with a warning, or with fewer bytes than RFC822.SIZE. Cleanup does not look at either. A message that was cut short does not match the archived file and stays held, so the effect is a wrong reason.
- While cleanup checks the flags for the last time, a server can report on its own that the message became a draft. Cleanup looks only at the answer to its own command.
- If a folder does not say whether it keeps the Draft flag, cleanup searches all its messages for drafts. It does not check that the search result is complete, so a linked draft could be missed. The search for moved messages compares the result with the message count of the folder.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Cleanup changes nothing in a folder that announced a new UIDVALIDITY after it was opened
- [ ] #2 A full message whose UID or FLAGS follow the contents is read, and an answer with parts of two messages is still refused
- [ ] #3 A full message whose FETCH has a warning, or fewer bytes than its size, is reported as not read
- [ ] #4 A message that becomes a draft during the last flag check is not moved
- [ ] #5 An incomplete search for drafts holds the message
<!-- AC:END -->
