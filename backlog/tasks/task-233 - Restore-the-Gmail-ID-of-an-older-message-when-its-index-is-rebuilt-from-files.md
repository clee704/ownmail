---
id: TASK-233
title: Restore the Gmail ID of an older message when its index is rebuilt from files
status: Done
assignee: []
created_date: '2026-12-30 22:25'
updated_date: '2027-01-02 05:45'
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
- [x] #1 Scanning a confirmed message into an empty database gives it the account and Gmail ID from its sidecar
- [x] #2 cleanup accepts the message afterwards without another prepare-cleanup run
- [x] #3 A confirmation that does not match the file, source or account is ignored
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Reproduced with a synthetic archive: after prepare-cleanup, a lost index and scan, the message had a local ID and the account from its From header, and cleanup held it.

- scan now checks the confirmation with the code that cleanup uses for an indexed message (verify_local and verify_unindexed share _verify_entry). If any check fails, or the source is not in the configuration, the message gets a local ID as before.
- If two different messages claim the same account and ID, the first file in name order gets it. The other is registered under its local ID, so cleanup holds it. A second copy of the same message is skipped as a duplicate.
- A moved IMAP message gets the ID in moved_from. The confirmation of any other IMAP message does not tell whether the download saved a UIDVALIDITY, so the message gets folder:uid@uidvalidity. Its email ID can then differ from the one before the loss.
- For a folder with a restored message, scan stores an empty UIDVALIDITY in the existing uid_validity entry. Downloads then add the UIDVALIDITY to their IDs in that folder. They recognize the restored messages, and a short ID from moved_from cannot hide new mail in a folder that was rebuilt.
- If a download ran between the loss and scan, its short IDs can already use the one in moved_from. Such a moved message gets a local ID.
- scan now reports a sidecar that it cannot read, and still indexes the message.
- import saves files in sources/local under a local ID, and rebuild only updates existing entries. Neither restores an identity. A message that an earlier scan registered under a local ID keeps it.
<!-- SECTION:NOTES:END -->
