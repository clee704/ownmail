---
id: TASK-231
title: Keep labels when relabel cannot list a folder
status: To Do
assignee: []
created_date: '2026-12-27 21:53'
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
- [ ] #1 relabel --apply with the server strategy removes no label of a folder that the scan could not open or search
- [ ] #2 The command names the folders that it could not check
- [ ] #3 Tests with a fake server cover a refused SELECT and a refused SEARCH, with and without --apply
<!-- AC:END -->
