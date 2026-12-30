---
id: TASK-232
title: Confirm older Gmail copies so that cleanup can consider them
status: In Progress
assignee: []
created_date: '2026-12-30 22:18'
labels:
  - gmail
  - cleanup
dependencies: []
priority: high
type: feature
ordinal: 202000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
ownmail cleanup holds every message saved before captures recorded their own proof (TASK-14.2): the sidecar has labels only, and nothing tells a complete label list from one saved after a failed label request. The hold is permanent, because no command can supply the missing proof. On an archive that began with those versions, cleanup can consider only the newest mail.

Add ownmail prepare-cleanup --source NAME for Gmail API sources. It reads each such message from Gmail again with the existing read-only login. When the account, message ID and contents match the saved file and every label that Gmail reports now is saved locally, it records that proof in the sidecar. Cleanup accepts the proof as it accepts the proof of a new capture, and still makes all of its own server checks for each message.

The saved labels belong to the user (doc-8), so the command never changes them. A message with a label that is only on the server stays held and is reported.

The maintainer asked for this work on 2026-12-30. It changes which messages cleanup may move to Trash, so it lands through a pull request. That request does not cover running the command or cleanup --apply on a real account.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 prepare-cleanup records proof only when the Gmail account, message ID and raw contents match the saved file and the server reports the message as finished mail
- [ ] #2 A message with a server label that is missing locally stays held, and the output names the missing labels
- [ ] #3 The command changes no .eml file, file name, saved label or database row, and sends Gmail only read requests
- [ ] #4 cleanup accepts the proof only while it matches the source, account, message ID and file contents, and still makes every existing server check
- [ ] #5 One missing, changed or unreadable message is reported and does not stop the run; a stopped run continues with the messages that have no proof yet
- [ ] #6 Rebuild, scan and label changes keep the proof
- [ ] #7 Tests cover each case above with synthetic mail, and the README and docs describe the command
<!-- AC:END -->
