---
id: TASK-242
title: Count the open folder as a label in Gmail over IMAP
status: Done
assignee: []
created_date: '2026-12-31 21:21'
updated_date: '2026-12-31 21:24'
labels:
  - gmail
  - imap
  - bug
dependencies: []
priority: high
ordinal: 212000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
When a folder is open, Gmail leaves the label of that folder out of X-GM-LABELS. Confirmed read-only against a real account: messages read from Trash have no \Trash label, and messages read from Inbox have no \Inbox label. The labels are complete only in All Mail.

ownmail takes the state of a Gmail message from its labels alone. For a source with host imap.gmail.com and active_downloads: true:

- Mail in Trash and Spam looks filed, so it is saved in the archive.
- Each message in Inbox, or in another label folder, has different labels there and in All Mail. ownmail takes that for a change during the scan, reports that some messages could not be checked, and saves no progress.
- If All Mail is not shown in IMAP, Inbox mail looks filed and is archived too early.

Sources without active_downloads read only All Mail and are not affected.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Mail in Gmail's Trash and Spam folders is discarded in a scan and a fresh read
- [x] #2 Mail read from Inbox is Active
- [x] #3 A message that is unchanged in All Mail and in its label folder does not make the scan incomplete
- [x] #4 Checked read-only against a real Gmail account
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
ownmail now adds the label of the open folder to what Gmail reports. All Mail needs none. Folders that the server marks as scheduled or with an unknown attribute get none, because their state already holds the message.

Without the \Trash or \Inbox label, the folder itself must be known, so only Gmail's own marks count: a user label called Sent or Papierkorb is no longer taken for a system folder.

Real account, read-only: a full scan with the old code was incomplete and called Trash mail eligible. With the fix the scan is complete and Trash mail is discarded. User labels, Spam and drafts are covered by tests only.

Mail that was saved from Trash or Spam before this fix stays in the archive.
<!-- SECTION:NOTES:END -->
