---
id: TASK-233
title: Restore the Gmail ID of an older message when its index is rebuilt from files
status: To Do
assignee: []
created_date: '2026-12-30 22:25'
labels:
  - gmail
  - cleanup
dependencies:
  - TASK-232
priority: low
type: enhancement
ordinal: 203000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
When the database is lost, scan registers a message saved before captures recorded their identity under a local ID and the account in its From header. Its Gmail message ID and account are gone, so cleanup holds it and prepare-cleanup cannot look it up.

prepare-cleanup (TASK-232) now writes the source, account and Gmail ID to the sidecar. scan can restore them from there, as it does for newer captures. For IMAP mail that was moved after its download, `moved_from` in the same entry has the ID from the download (TASK-246). Messages that were never confirmed stay as they are now.

Found by reading register_scanned_email in ownmail/archive.py during TASK-232; not reproduced.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Scanning a confirmed message into an empty database gives it the account and Gmail ID from its sidecar
- [ ] #2 cleanup accepts the message afterwards without another prepare-cleanup run
- [ ] #3 A confirmation that does not match the file, source or account is ignored
<!-- AC:END -->
