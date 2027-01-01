---
id: TASK-254
title: 'Delete forever only from Trash, and keep deletion inside the archive'
status: To Do
assignee: []
created_date: '2027-01-01 17:47'
labels:
  - security
  - storage
  - web
dependencies: []
priority: medium
type: bug
ordinal: 222000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the security audit of 2027-01-01 (web F2, storage S1, S2, S12). Needs sign-off from the maintainer because it changes which files ownmail deletes, and it lands through a pull request.

`POST /delete-forever` passes its IDs to `permanently_delete_emails` (`ownmail/web.py:1688`, `ownmail/archive.py:364`). That function removes the file, the sidecar and the row of every given message and never checks that the message is in Trash. One accepted request therefore skips the 30-day Trash, which is the only recovery step. The reader offers the action only in Trash. Files are also removed before the rows, outside a transaction, so a failed row delete leaves rows that point at missing files.

Delete forever, empty Trash and the automatic expiry build a path from the `filename` in the index and act on it (`ownmail/archive.py:374-379`, `ownmail/archive.py:405-410`). Trash and restore move files the same way. Nothing checks that the path is inside the archive. In an experiment on synthetic data, a row whose name held `..` or an absolute path made ownmail remove a file outside the archive. The index alone then decides which file is removed, which conflicts with the invariant that the files are the source of truth.

Index connections keep the SQLite default `trusted_schema` on (`ownmail/database.py:210-213`), so a planted index can carry triggers and views that run inside the statements of ownmail.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 `permanently_delete_emails` removes only messages whose `trashed_at` is set; for any other ID the file, the sidecar and the row stay
- [ ] #2 Delete forever, empty Trash and automatic expiry skip and report a row whose file resolves outside the Trash folder of the archive
- [ ] #3 Trash and restore skip and report a row whose file resolves outside the archive
- [ ] #4 Every index connection turns `trusted_schema` off
<!-- AC:END -->
