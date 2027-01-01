---
id: TASK-246
title: Confirm IMAP mail that was moved to another folder after it was downloaded
status: In Progress
assignee: []
created_date: '2027-01-01 00:16'
updated_date: '2027-01-01 01:14'
labels:
  - imap
  - cleanup
dependencies: []
priority: medium
type: enhancement
ordinal: 216000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An archived IMAP message is named by the folder and UID it had when it was downloaded. When the owner later moves it, for example from Inbox to an archive folder, or renames the folder, that name no longer finds it. prepare-cleanup reports it as absent, and cleanup never moves it, although the server still has the same message. docs/archive.md lists this as a limit.

Confirmed against a real archive after the first full cleanup run in TASK-236: apart from a few messages linked to Inbox or Drafts, every archived message that stayed on the server was of this kind, and its full contents in the new folder equal the archived file.

To settle before building it:

- How to find the new place. The full contents have to match, so a cheap search, such as by Message-ID, can only suggest messages to read. The archived copies that downloads record in sync_state can help, but the archive above had none.
- Labels. The sidecar has the old folder as its label, and prepare-cleanup holds a message that has a label only on the server, because the owned labels belong to the user. A moved message always has one.
- Where the new folder, UIDVALIDITY and UID are kept. They have to be in the sidecar, so that they survive a rebuild of the index.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 prepare-cleanup confirms a moved message when exactly one server message outside Trash and Junk has the same full contents
- [ ] #2 A message with no such copy, with several, or with a folder that cannot be read stays held with a reason that says which
- [ ] #3 Cleanup checks the new place as it checks any other, including the links to Inbox and Drafts
- [ ] #4 The owned labels do not change without the user's decision
- [ ] #5 The new place survives a rebuild of the index from the files
- [ ] #6 docs/archive.md describes what is still not found
<!-- AC:END -->
