---
id: TASK-254
title: 'Delete forever only from Trash, and keep deletion inside the archive'
status: Done
assignee: []
created_date: '2027-01-01 17:47'
updated_date: '2027-01-02 06:03'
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
- [x] #1 `permanently_delete_emails` removes only messages whose `trashed_at` is set; for any other ID the file, the sidecar and the row stay
- [x] #2 Delete forever, empty Trash and automatic expiry skip and report a row whose file resolves outside the Trash folder of the archive
- [x] #3 Trash and restore skip and report a row whose file resolves outside the archive
- [x] #4 Every index connection turns `trusted_schema` off
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
- One check, `EmailArchive._owned_path`, covers delete forever, empty Trash, expiry, Trash and restore. It follows links in the file and in its folder, and refuses a name that leads elsewhere or names a folder. The label editor uses the same check. The archive folder can be a symbolic link. Its `trash` folder cannot, because deletion would then act outside the archive.
- Each deletion is one transaction: remove the row, remove the file, remove the sidecar, commit. If the row cannot be removed, the files stay. If the run stops after the file is gone, the row is still in Trash and the next run removes it with the sidecar. Removing the row first would leave a file that `verify` or `rebuild` could bring back as mail outside Trash.
- A file that cannot be removed no longer stops the run. Its row stays in Trash.
- Trash and restore raise `OutsideArchive`, which rolls the row back. `reconcile` and the bulk actions of the reader go on with the next message. The reader answers 409 when a message was refused, so it no longer claims success. The server output names the message and the reason.
- `connect_index` opens every index connection with `trusted_schema` off. The sign-in store and the in-memory spelling list are not the index and keep their own connections. This setting limits the functions and virtual tables that stored triggers and views can use. A planted trigger that only changes tables still runs.
- Seven existing tests deleted messages that were never in Trash. They now move them to Trash first.

- Each move and each deletion takes the database write lock first and the sidecar lock second, for one message at a time, as the other callers do. The path check runs inside both locks. If the lock file cannot be created or taken, the message stays, is reported, and the run goes on.

Review follow-up:

- A file that another message names too is never moved or deleted. The names are compared without case, `./`, Unicode form and linked folders. Moves need the check as well, because a file that goes to Trash with the wrong message is later deleted with it. An entry whose own file is a link to this file is not found, because that would need a look at every file of the archive. The check reads the filename index for each message: about 20 ms in a synthetic index of 200,000 messages.
- Only names that end in `.eml` are accepted. This protects the index, its extra files, the lock file and the label files with one rule. Import and scan register no other names.
- Expiry checks the 30 days again in the transaction that deletes the message.
- Files are removed only after exactly one row is removed. If the message file is gone and a later step fails, the message is reported as incomplete and the next deletion finishes it.
- An index error for one message (a constraint, a trigger or text that is not UTF-8) is reported and the run goes on. Any other index error ends the run with a partial report.
- Restore refuses a message whose file is neither in Trash nor at its original place. A move to Trash refuses a `trash` folder that is a link.

- A new name must pass the same check as an existing one: relative, inside the archive after links, and not a folder. A failed move removes the `moved_` folder that it made.
- A run that is stopped, for example with Ctrl-C, still prints what it kept. `download` and `serve` print an error of the automatic expiry and go on.
- The test for direct index connections reads the syntax tree, so it also finds an aliased import.

- Restore takes a file at the original place for its own message only when the content has the stored hash. Without a stored hash it refuses.
- A new name that another message has in the index counts as taken, even if that file is missing. The message then goes to a `moved_` folder.
- Empty Trash and expiry read only the IDs first. The file name is read for each message, so one damaged name is reported and the others are deleted.
<!-- SECTION:NOTES:END -->
