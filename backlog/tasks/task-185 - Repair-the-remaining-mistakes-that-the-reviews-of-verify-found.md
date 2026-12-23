---
id: TASK-185
title: Repair the remaining mistakes that the reviews of verify found
status: Done
assignee: []
created_date: '2026-12-23 03:59'
updated_date: '2026-12-23 08:01'
labels:
  - bug
dependencies: []
priority: medium
ordinal: 158000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found by the reviews of TASK-184. All existed before it. Only item 6 can lose a message.

1. Two identical messages that are both moved to new names: verify --fix updates one entry, removes the other, and leaves its file unregistered until the next scan.
2. Verify looks for unregistered files only in emails/ and sources/, and only for names ending in lowercase .eml, but scan also finds others. An archive with such files can report that all checks passed.
3. An extra copy that another entry names with an absolute path, or through a linked folder, is deleted, and that entry is left without a file until the next verify --fix.
4. If a message is deleted while a rebuild of that single message runs, and another message gets its row number, the words of the first are added to the second.
5. An entry without a file name stops verify with an error.
6. Two identical messages are in Trash. If the web reader deletes one forever at the moment when verify --fix has compared them and deletes the other, both are gone.
7. If verify --fix removes the entries of missing files at the moment when the web reader has recorded a move to or from Trash but not yet moved the file, the entry of that message is removed. The file stays, and scan registers it again.
8. Scan waits forever on a named pipe whose name ends in .eml.
9. On a case-sensitive disk, two registered names that differ only in case and are hard links to one file: verify --fix removes one entry and leaves its name on the disk, and later runs do not report it.
10. A registered file whose name ends in .eml.duplicate is renamed by verify --fix and can lose its entry. ownmail never registers such a name.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each case above is fixed with a test, or documented
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Fixed with tests: 1, 2, 3, 4, 5, 7, 8. Documented in docs/archive.md: 6, 9, 10.

- 2 and 8: verify and scan share one list of unregistered files. Scan reports a named pipe as an error and continues.
- 1 and 2: verify gives a moved file only to an entry on the same side of Trash. Trash empties itself, so a file outside it must not get a trashed entry.
- 3: names are compared after links in their folder are resolved.
- 7: moves to and from Trash rename the file under the database write lock, and verify removes entries under the same lock. If the rename fails, the entry stays unchanged.
- Found by the review and also fixed: moving a message to or from Trash replaced another file that had its new name. The message now goes to a new folder beside that file and keeps its file name.
- 2: that list compares files as well as names. Otherwise scan could register one file twice, for example after .eml became .EML.
- Not fixed here: an import can still replace a file that a move from Trash puts back at the same moment. Import also replaces files without any concurrency, so TASK-186 covers both.
- 6: a lock does not help. The reader would wait and then delete the remaining copy, as if the user had clicked a second later. Keeping all duplicates in Trash would prevent it, but changes the agreed rule for duplicates.

The criterion first asked for a test of every case. It now asks for a test only of the fixed ones, because a test of a documented case would only pin the unwanted behavior.
<!-- SECTION:NOTES:END -->
