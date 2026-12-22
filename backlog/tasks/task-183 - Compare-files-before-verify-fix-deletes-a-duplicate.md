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

The duplicate step was rewritten instead of patched, because it deleted files one by one while still choosing which to keep.
- Files that share a recorded hash are grouped by their bytes. One file of each group stays: a copy outside ownmail's Trash before one in Trash, approved on 2026-12-22 because Trash empties itself after 30 days, and then the newest.
- Each extra file is renamed to end in .eml.duplicate, compared with its survivor once more, and then deleted, so a file that another command puts in its place is safe, and scan never takes it for mail. Its entry goes after it, so a kept file keeps its entry. The next verify --fix renames a file that a killed run left, and continues.
- Never deleted: a link, a file outside the archive, a file that another entry names, a file that cannot be read, and a file that changed meanwhile. They are listed.
- A file or folder that cannot be read is reported. Before, verify stopped, or on newer Python versions took the file for missing and removed its entry.
- The advice for corrupted files no longer says to delete them unseen.

- Each extra copy is handled in one database transaction that takes the write lock first, so its file, entry and the emptied search index change together and no entry moves meanwhile.
- verify --fix takes the download lock, because a download renames a new file over an old name and could replace the survivor between its comparison and the deletion. The one that starts second exits with 75.
- A name that cannot be restored, or that is a link, leaves the file set aside and listed, and its entry stays.
- Not protected: another program that writes into or replaces the surviving file in the instant between the comparison and the deletion. Copies whose recorded hashes differ are not found, as before.

Reviewed by gpt-6.3-astra and Claude Fable. Older problems that they found in other parts of verify are in TASK-184.
<!-- SECTION:NOTES:END -->
