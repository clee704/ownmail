---
id: TASK-247
title: Handle two rare IMAP server answers during cleanup
status: To Do
assignee: []
created_date: '2027-01-01 01:37'
labels:
  - imap
  - cleanup
dependencies: []
priority: low
ordinal: 217000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Two findings from the reviews of TASK-246. Both existed before it, both need a server that behaves unusually, and neither was seen on a real server.

- A server can announce a new UIDVALIDITY while a folder is open, although RFC 9051 has it sent when the folder is opened. If it also gives the UID to another message before STORE or EXPUNGE, cleanup would change that message. Cleanup checks the UIDVALIDITY when it opens the folder and again after the move, but not directly before these commands.
- A server can send the UID and FLAGS after the BODY[] literal. The parser for full messages refuses this order, so the message stays held although the answer is valid. The parser for headers accepts a UID after the literal.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Cleanup changes nothing in a folder that announced a new UIDVALIDITY after it was opened
- [ ] #2 A full message whose UID or FLAGS follow the contents is read, and an answer with parts of two messages is still refused
<!-- AC:END -->
