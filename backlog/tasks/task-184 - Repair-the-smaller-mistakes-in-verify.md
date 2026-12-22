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
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each case above has a test and is fixed or documented
<!-- AC:END -->
