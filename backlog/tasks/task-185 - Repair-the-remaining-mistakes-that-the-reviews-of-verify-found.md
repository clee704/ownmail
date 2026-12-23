---
id: TASK-185
title: Repair the remaining mistakes that the reviews of verify found
status: To Do
assignee: []
created_date: '2026-12-23 03:59'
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
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each case above has a test and is fixed or documented
<!-- AC:END -->
