---
id: TASK-276
title: Keep cached Active mail when the folder list comes with a warning
status: Done
assignee: []
created_date: '2027-01-02 04:57'
updated_date: '2027-01-02 06:00'
labels:
  - imap
  - active
dependencies: []
priority: low
type: bug
ordinal: 244000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in TASK-245 by reading the code; not reproduced.

The live view reads the list of folders and does not check whether the server added a warning to it. If such a list lacks a folder, the cached messages of that folder look gone and can be dropped from the Active view. TASK-245 covers the same case for searches.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 If the folder list comes with a warning, the live view drops no cached message and no pending capture of a folder that the list lacks
- [x] #2 The refresh is reported as incomplete, and mail in the listed folders still downloads
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
A warned folder list makes the whole refresh incomplete, so no cached message is dropped and the saved position and pending captures stay. A single message in a folder that the list lacks is reported as unconfirmed, also for prepare-cleanup. Gmail cleanup now refuses such a list, as cleanup on other servers already did.

If a server warns with every folder list, mail still downloads, but no refresh completes: unlike for a search, no count shows whether the list is complete.

Left open: if a warned list in Gmail over IMAP lacks the Scheduled folder, a scheduled message can be downloaded as finished mail. Holding all mail in that case would stop downloads for an account that always warns.
<!-- SECTION:NOTES:END -->
