---
id: TASK-183
title: Compare files before verify --fix deletes a duplicate
status: To Do
assignee: []
created_date: '2026-12-22 18:17'
labels:
  - bug
dependencies: []
priority: high
ordinal: 156000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
ownmail verify --fix finds duplicates by the content hash that the database records, keeps the newest row and deletes the other rows' .eml files. It does not read the files first. If a recorded hash is wrong, for example because the file changed after it was recorded, it deletes a unique message.

The first phase of verify already reports such a file as corrupted, but the duplicate step does not use that result.

Recommendation: delete a file only when its bytes equal those of the file that stays, and report the pair otherwise. This changes when ownmail deletes mail files, so it needs the maintainer's approval and a pull request. Found in the review of PR #7.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A file whose content differs from the kept file is never deleted, whatever hash the database records
- [ ] #2 A pair that is not deleted is reported
- [ ] #3 Real duplicates are still removed
<!-- AC:END -->
