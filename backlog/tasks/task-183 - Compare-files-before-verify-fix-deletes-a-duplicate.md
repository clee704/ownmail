---
id: TASK-183
title: Compare files before verify --fix deletes a duplicate
status: Done
assignee: []
created_date: '2026-12-22 18:17'
updated_date: '2026-12-22 18:22'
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
- [x] #1 A file whose content differs from the kept file is never deleted, whatever hash the database records
- [x] #2 A pair that is not deleted is reported
- [x] #3 Real duplicates are still removed
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Approved by the maintainer on 2026-12-22: delete only when the contents match exactly, and report the pair otherwise.

- Files are compared byte by byte before one is deleted. A pair that differs, or a file that cannot be read, is listed and kept, and the duplicate issue then counts as open.
- Two entries that name one file now lose only the extra entry. Before, the shared file was deleted.
- The search index is reset only when something was removed.
- An entry is removed before its file, so an error leaves an extra file instead of an entry without one. A file that cannot be read or deleted is listed, and verify continues.
- Left as found: when two entries name one missing file, one run removes only one of them, and the next run removes the other.
- A copy outside ownmail's Trash stays before one in Trash, approved by the maintainer on 2026-12-22. Before, a newer copy in Trash stayed, and Trash empties itself after 30 days.
<!-- SECTION:NOTES:END -->
