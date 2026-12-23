---
id: TASK-187
title: Keep scan from registering a file that another command is saving
status: Done
assignee: []
created_date: '2026-12-23 17:07'
updated_date: '2026-12-23 17:50'
labels:
  - bug
dependencies:
  - TASK-186
priority: medium
ordinal: 160000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
`import` and `download` save a message file before they add its entry. If `ownmail scan` lists files in between, it sees one without an entry, waits for the write lock, and then registers it under the account it derived or was given. If that account differs, two entries name one file. A later `verify --fix`, or a move to Trash through one entry, then affects the message of the other.

Found in the first review of TASK-186 and reproduced there with both `import` and the first download. TASK-186 keeps a new message from taking a file that an entry already names, but `scan` does not look again before it registers a file.

`download` has a similar gap, found in the second review: it saves its first file before it takes the write lock. If a restore from Trash has just put back an identical message of another account of the same source, the download uses that file and both entries name it. Taking the lock before the file is saved, as `import` does, would close both gaps on that side.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A file that import or download is saving while scan runs ends up with one entry
- [x] #2 scan still registers files that no entry names
- [x] #3 A download does not use a file that a restore from Trash is still registering
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decisions:
- `scan` takes the write lock before it registers a file, and skips the file if an entry names it by then. It counts as a skipped duplicate. A message that is already registered needs no lock, so a scan that finds only duplicates still works while another command writes.
- `download` takes the write lock before it saves a file, as `import` does. After a failed save it commits, so that other commands do not have to wait during the next download.
<!-- SECTION:NOTES:END -->
