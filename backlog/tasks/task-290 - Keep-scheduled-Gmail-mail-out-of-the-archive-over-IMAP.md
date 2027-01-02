---
id: TASK-290
title: Keep scheduled Gmail mail out of the archive over IMAP
status: Done
assignee: []
created_date: '2027-01-02 07:34'
updated_date: '2027-01-02 08:27'
labels:
  - gmail
  - imap
  - capture
dependencies: []
priority: medium
ordinal: 258000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Gmail shows a message set with Schedule send in All Mail over IMAP without a label, a special flag or a Scheduled folder (seen on a real account in TASK-241). The download searches All Mail for drafts, the SubmitPending keyword and Inbox mail only, so it takes such a message for filed mail and would save it before it is sent. If the owner then edits or cancels it, the archive keeps a message that was never sent. This follows from the code; it was not seen in a download. Cleanup already finds these messages with Gmail's in:scheduled search (ownmail/providers/gmail_imap_cleanup.py), and the download can use the same search in _active_uids in ownmail/providers/live_imap.py.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A Gmail message that in:scheduled finds is not saved to the archive, also when the folder is read in full, and is shown as Active
- [x] #2 The message is saved after it is sent, and a cancelled one is treated as a draft
- [x] #3 A failed in:scheduled search does not let a scheduled message be saved
- [x] #4 docs/archive.md describes how scheduled Gmail mail is found over IMAP
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The check runs on each message that looks finished, in both listings and in the final read before capture, and it costs one search for each batch. It asks Gmail for the messages that are not drafts and that in:scheduled does not find, so a message that the server leaves out, that is gone, or that became a draft during the read is held instead of saved. Each download also searches All Mail for scheduled mail, together with Inbox mail, so a message scheduled after a listing is found in the next one. A read-only check on a real account showed that Gmail answers these searches. The download of a real scheduled message was not tested; the search itself found one in TASK-241.

Cleanup, prepare-cleanup and reconcile use the same final read. If Gmail refuses the search, they hold the message too; this is intended.

An account without active_downloads has no Active state and is unchanged. Snoozed mail is filed mail for the download and is unchanged too.
<!-- SECTION:NOTES:END -->
