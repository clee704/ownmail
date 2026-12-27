---
id: TASK-229
title: Report an IMAP folder whose search fails
status: To Do
assignee: []
created_date: '2026-12-27 01:32'
labels:
  - imap
dependencies: []
priority: medium
ordinal: 199000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
When the server answers SELECT but refuses the SEARCH for the UIDs of a folder, the run takes the folder for empty and reports no error. If the folder was just rebuilt, the run also stores the new UIDVALIDITY with position 0, so the next run does not know that the folder was rebuilt: it lists the mail as in an ordinary folder, where a new message with the same Message-ID, sender headers and size as another one counts as its copy and is not downloaded. Reproduced with a fake server in the TASK-221 review; older than that task. TASK-221 already has a way to report a folder that could not be checked and to keep the stored position.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A run in which the SEARCH of a folder fails reports an error and names the folder
- [ ] #2 The stored position of that folder does not change, so the next run lists its mail
- [ ] #3 Tests cover an incremental run, a full scan and a rebuilt folder with a fake server
<!-- AC:END -->
