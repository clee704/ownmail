---
id: TASK-184
title: Repair the smaller mistakes in verify
status: In Progress
assignee: []
created_date: '2026-12-22 18:35'
updated_date: '2026-12-23 03:59'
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

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Fixed with tests: 1, 3, 4, 5, 6, 10, 11, 12, and the ./old.eml half of 7. Documented in docs/archive.md, with tests: the link half of 7, and 8, because deleting label files needs a decision.

Item 2: a new message no longer gets a row number that the search index still knows, so it cannot match the words of a deleted message. This also covers mail deleted forever in the web reader. The old words still go only with a rebuild. No schema change.

Item 9 was already fixed by TASK-165: removing duplicates clears the index marks, and verify reports the messages that wait for a rebuild. A test now covers it.

Item 12: an extra copy whose name does not end in .eml is now kept and listed, so a killed run can no longer leave one with another name. Restoring such files was tried first and removed, because three reviews in a row found ways for it to rename registered mail. Ownmail itself gives every message a name that ends in .eml.

A test for counting fixed duplicates relied on item 1 and now uses an unreadable copy. delete_account_sync_state had no callers and is removed.

Reviews (gpt-6.3-astra, Fable) found no new way to delete the only copy of a message. Fixed from them: an entry that gets another name during the check stays; a similar name counts as the same file only if the disk says so; a name with a null character no longer stops verify; duplicate removal is fast again.

A second review by gpt-6.3-astra found mistakes in those fixes, now fixed with tests: an entry that another command adds during the removal, under a similar name, keeps its file; a copy that moves to Trash meanwhile no longer stops verify; and a copy stays if a similar name cannot be compared.

A third review by the same model also found that, where file searches ignore case, verify --fix could delete a file whose name ends in .DUPLICATE. It is now left alone. Accepted from Fable's second review: removing many duplicates is slower while another command writes to the index, because the names are read again after each write.

From the fourth review: the entry of a missing file is removed only if the file is still missing at that moment, and a name that cannot be compared no longer hides a moved file.

Among copies that are all in Trash, verify --fix now keeps the one trashed last. Before, it could keep the one that Trash deletes first, so the message disappeared too early. Dismissed: a row number at the largest possible value, which no archive reaches. Older mistakes outside this task went to a new task.
<!-- SECTION:NOTES:END -->
