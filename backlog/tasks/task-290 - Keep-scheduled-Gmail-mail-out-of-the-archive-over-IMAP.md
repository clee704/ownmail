---
id: TASK-290
title: Keep scheduled Gmail mail out of the archive over IMAP
status: To Do
assignee: []
created_date: '2027-01-02 07:34'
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
- [ ] #1 A Gmail message that in:scheduled finds is not saved to the archive, also when the folder is read in full, and is shown as Active
- [ ] #2 The message is saved after it is sent, and a cancelled one is treated as a draft
- [ ] #3 A failed in:scheduled search does not let a scheduled message be saved
- [ ] #4 docs/archive.md describes how scheduled Gmail mail is found over IMAP
<!-- AC:END -->
