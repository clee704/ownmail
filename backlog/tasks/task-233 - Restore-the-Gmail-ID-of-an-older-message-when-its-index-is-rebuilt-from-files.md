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
- A confirmation with moved_from restores nothing. A wrong older ID could make a later download skip other mail. The message gets a local ID, and cleanup holds it.
- The confirmation of an IMAP message does not tell whether the download saved a UIDVALIDITY, so the message gets folder:uid@uidvalidity, which cannot name another message. Its email ID can differ from the one before the loss. The next download can list the message under the short ID. It then fetches the message again, finds the same contents and stores no second copy.
- relabel leaves such an IMAP message untouched, as it did when the message had a local ID, because it compares the exact ID.
- If two files that are not identical claim the same account and ID, the first in name order gets it. The other is registered under its local ID, so cleanup holds it. An identical file is skipped as a duplicate.
- scan takes the download lock before it opens the archive and holds it for the whole run, except with --dry-run. An overlapping download could not hide new mail, but it could store a message twice, and for the Gmail API it could replace the entry that scan just made and leave the old search text and labels in the index.
- scan now reports a sidecar that it cannot read, and still indexes the message.
- cleanup now reads a sidecar only as UTF-8 without a byte order mark, as scan, prepare-cleanup and all other readers do. It holds a message with any other sidecar.
- Someone who can write in the archive folder could plant a confirmation that makes a later download skip another message. This is accepted: a capture record in a sidecar already has the same effect, and that person can also change or delete the mail itself.
- import saves files in sources/local under a local ID, and rebuild only updates existing entries. Neither restores an identity. A message that an earlier scan registered under a local ID keeps it.
<!-- SECTION:NOTES:END -->
