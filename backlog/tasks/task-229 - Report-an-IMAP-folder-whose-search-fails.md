---
id: TASK-229
title: Report an IMAP folder whose search fails
status: Done
assignee: []
created_date: '2026-12-27 01:32'
updated_date: '2026-12-27 14:22'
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
- [x] #1 A run in which the SEARCH of a folder fails reports an error and names the folder
- [x] #2 The stored position of that folder does not change, so the next run lists its mail
- [x] #3 Tests cover an incremental run, a full scan and a rebuilt folder with a fake server
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Report a folder whose UID SEARCH fails through uncertain_folders, as TASK-221 does. 2. Keep its stored position in the incremental and the full scan. 3. Add fake-server tests for both scans and a rebuilt folder.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Review base: 2ff1782.

A failed SEARCH (a NO or BAD answer) now adds the folder to uncertain_folders, the TASK-221 mechanism, and prints its name. The run counts an error for a folder that it downloads from, so it stores no sync state. This also covers the search of a date filter and sync-check, which listed the mail of such a folder as deleted from the server.

Choice: a folder that only provides labels (an excluded folder, or a Gmail label) is named in the output and keeps its position, but does not count as an error. An error there would stop every run from storing its state while no mail can be missed.

Checks: the new tests failed before the change. tests/test_imap_provider.py (302 tests), the smoke tests and the push checks from 2ff1782, with the full suite and coverage, passed.

Next action: none after the merge.
<!-- SECTION:NOTES:END -->
