---
id: TASK-184
title: Repair the smaller mistakes in verify
status: To Do
assignee: []
created_date: '2026-12-22 18:35'
labels:
  - bug
dependencies: []
priority: medium
ordinal: 157000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found by the reviews of TASK-183. None deletes a mail file.

1. Two entries that name one missing file: one run removes only one of them but counts two.
2. After an entry is removed, its words stay in the search index. A new message that gets the same row number then matches them. The index is contentless, so only a rebuild clears them.
3. Removing a missing file's entry resets the sync state of its account with SQL LIKE, where _ matches any character, so a_b@example.com also resets axb@example.com. The effect is one needless full check of that mailbox.
4. On a case-insensitive disk, an entry that differs from its file only in case makes the file look unregistered.
5. An archive with files but an empty index reports that all checks passed.
6. On a case-insensitive disk, two entries whose names differ only in the case of an accented letter count as two files. If one of them is an extra copy, the other entry can lose its file. The message stays in the surviving copy.
7. An entry whose path is written another way, such as ./old.eml, or whose file is a link to an extra copy, is left without a file when that copy is deleted. The message stays in the surviving copy, and the next verify --fix removes the entry.
8. The label file (.json) of a deleted copy stays. Different mail that later gets the same path would take its labels.
9. After duplicates are removed, a rebuild of one message leaves the others out of the search index, and verify then reports nothing.
10. A named pipe that is registered as mail makes verify wait forever.
11. When the kept copy cannot be read during the last comparison, the output names the other copy.
12. When a run is killed while it handles an extra copy whose name does not end in .eml, later runs list the file as unreadable and do not restore its name.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each case above has a test and is fixed or documented
<!-- AC:END -->
