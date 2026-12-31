---
id: TASK-238
title: >-
  A download stops when another command holds the database for more than five
  seconds
status: Done
assignee: []
created_date: '2026-12-31 05:01'
updated_date: '2026-12-31 21:02'
labels:
  - storage
dependencies: []
priority: low
type: bug
ordinal: 208000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
test_download_leaves_a_file_that_a_restore_is_registering failed once on a busy worker with "database is locked" and passed 20 of 20 repeats on another machine. The download waits for the write lock with SQLite's default limit of five seconds. The test holds the lock for one second by design, so a stall of four more seconds fails it. Holding it for 5.5 seconds in the test gives the same error.

In real use, a download stops with this error if another command holds the write lock for longer.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A download that meets a longer lock waits, or stops with a message that says what to do
- [x] #2 The test passes when the other thread holds the lock for six seconds
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
A download, including a live capture, now waits 30 seconds for the write lock. A longer wait would also delay Ctrl-C, because SQLite does not return to Python while it waits. After that the command stops with a message that tells the user to run it again when the other command has finished, and the web page shows the same reason. The other commands keep the five-second wait and show the same message. Checked with the original test holding the lock for six seconds: it passes with the new wait and fails with a five-second one.
<!-- SECTION:NOTES:END -->
