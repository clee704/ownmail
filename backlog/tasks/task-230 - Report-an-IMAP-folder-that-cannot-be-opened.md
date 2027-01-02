---
id: TASK-230
title: Report an IMAP folder that cannot be opened
status: Done
assignee: []
created_date: '2026-12-27 21:53'
updated_date: '2027-01-02 04:43'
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
- [x] #1 A scan names every folder that the server refuses to open
- [x] #2 A folder that the run downloads from keeps its stored position, and the run counts an error
- [x] #3 The task records how folders that can never be opened are treated
- [x] #4 Tests cover a full and an incremental scan with a fake server
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
A refused SELECT (a NO or BAD answer) now adds the folder to uncertain_folders, like a refused SEARCH from TASK-229, and prints its name. This covers each SELECT of a full, incremental and date-filtered scan. A lost connection still ends the scan. sync-check lists such a folder under "Could not check"; before, it listed its mail as deleted from the server. If All Mail of Gmail over IMAP cannot be opened, the run still stops, and now names the folder for a BAD answer too.

Folders that can never be opened:
- LIST marks a folder \Noselect or \NonExistent: it holds no mail, so the scan skips it without a message. The flags are now compared without regard to case, and \NonExistent is new, because RFC 5258 says that it implies \Noselect.
- Any other folder counts as an error in each run that downloads from it. The server offers it as selectable, so a refusal can be temporary or a missing permission, and mail there can be missed. A user who accepts that can add the folder to exclude_folders; it is then still named, but is no error.
- A folder that only provides labels is named and keeps its position, without an error, as in TASK-229.

Checks: with the old provider code, 11 of the new test cases failed. tests/test_imap_provider.py passes with the change. Not tried against a real server.
<!-- SECTION:NOTES:END -->
