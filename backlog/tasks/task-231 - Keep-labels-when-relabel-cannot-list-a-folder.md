---
id: TASK-231
title: Keep labels when relabel cannot list a folder
status: Done
assignee: []
created_date: '2026-12-27 21:53'
updated_date: '2027-01-02 04:47'
labels:
  - imap
dependencies: []
priority: high
type: bug
ordinal: 201000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
ownmail relabel --apply with the server strategy replaces the labels of a message with the folders found in the scan. When one folder cannot be opened or searched, the scan has no entry for it. A message that is also in another folder then loses the label of the unlisted folder, in the sidecar and in the database. The command does not look at provider.uncertain_folders. The union strategy only adds labels and is not affected.

Found by reading _relabel_source in ownmail/commands.py during TASK-229; not reproduced. A folder that cannot be opened is not in uncertain_folders yet; see the task on reporting it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 relabel --apply with the server strategy removes no label of a folder that the scan could not open or search
- [x] #2 The command names the folders that it could not check
- [x] #3 Tests with a fake server cover a refused SELECT and a refused SEARCH, with and without --apply
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
With the server strategy, relabel now keeps an existing label if its folder is in provider.uncertain_folders, and still corrects the labels of all other folders. Both strategies, with and without --apply, end with a "Could not check" line that names the folders. The list also holds a folder whose UIDVALIDITY the scan could not confirm, so its labels are kept too. The output, the help text and docs/archive.md say this.

Not covered: if a folder opens and lists its UIDs but refuses the FETCH of its headers, the scan does not report it, and the server strategy can still remove its label.

Checks: the new test covers a refused SELECT and a refused SEARCH, each with and without --apply, and compares the sidecar and the database. All four cases failed with the old command, and with only the label protection removed. Not tried against a real server.
<!-- SECTION:NOTES:END -->
