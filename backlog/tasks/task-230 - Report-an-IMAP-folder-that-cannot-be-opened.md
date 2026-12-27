---
id: TASK-230
title: Report an IMAP folder that cannot be opened
status: To Do
assignee: []
created_date: '2026-12-27 21:53'
labels:
  - imap
dependencies: []
priority: medium
type: bug
ordinal: 200000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
When the server refuses to SELECT a folder, a scan skips it and prints nothing. The full scan (_get_folder_uids in ownmail/providers/imap.py) returns an empty list, and the incremental scan goes on to the next folder without keeping its stored position. The run then ends without an error although it did not look for new mail there. TASK-229 fixed the same silence for a folder that opens but refuses the SEARCH, and its uncertain_folders list can carry this case too.

Found by reading the code during TASK-229; not reproduced against a server. Some servers list folders that can never be opened, so first settle whether each of those should count as an error in every run.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A scan names every folder that the server refuses to open
- [ ] #2 A folder that the run downloads from keeps its stored position, and the run counts an error
- [ ] #3 The task records how folders that can never be opened are treated
- [ ] #4 Tests cover a full and an incremental scan with a fake server
<!-- AC:END -->
