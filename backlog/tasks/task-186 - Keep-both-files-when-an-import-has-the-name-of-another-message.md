---
id: TASK-186
title: Keep both files when an import has the name of another message
status: Done
assignee: []
created_date: '2026-12-23 08:01'
updated_date: '2026-12-23 17:39'
labels:
  - bug
dependencies: []
priority: high
ordinal: 159000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The name of an imported file comes from the message's Message-ID and date, and all accounts share one folder. If two accounts import different copies of one message, such as a mailing list post with other Received lines, the second file replaces the first. Both entries then name one file, and with --move the first copy is gone. This needs no concurrency and was reproduced on master.

The same write can replace a file that a restore from Trash has just put back, and a restore can replace a file that an import writes after the restore has checked that the name is free (found in the third review of TASK-185).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Importing a different copy of a message for another account keeps both files, and each entry names its own
- [x] #2 Neither an import nor a move to or from Trash replaces a file that appeared after its check
- [x] #3 Importing or downloading a message again after an interrupted run still works and leaves no extra copy
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decisions:
- A new message whose name is taken gets a number in its name, such as `_2`. A name is taken if a file has it, or if an entry has it although the file is missing.
- A file with the same contents and no entry is from an interrupted run and is used again.
- Files are renamed with one system call that fails if the new name is taken: `renamex_np` on macOS, `renameat2` on Linux. Python has no function for it, so it is called through `ctypes`. A first version made a hard link and then removed the old name. A kill in between left a file with two names, so it was dropped.
- `verify --fix` uses the same rename to set a duplicate aside and to give its name back.
- `import` takes the write lock before it saves a file, so two imports cannot use one file.

Also fixed, found on the way:
- `import --move` of a file inside the archive deleted it if another entry named it, or if it already had its archive name.
- A short write could save only part of a message.

Known limits:
- Some disks, such as exFAT, do not have this rename. There a file that appears between the check and the rename is still replaced.
- If the commit of a Trash move fails and another program writes a file at the old name in that moment, both files are kept, but the entry names the other one.
- A kill during a restore to a taken name, or a move of the first copy to Trash between an interrupted import and its rerun, can leave an extra file without an entry.
- `verify --fix` reports a file that has two names because an earlier unreleased version was killed during a restore. It no longer removes the second name itself.
- `scan` can still register a file that another command is saving, and a download can use a file that a restore is still registering: TASK-187.
<!-- SECTION:NOTES:END -->
