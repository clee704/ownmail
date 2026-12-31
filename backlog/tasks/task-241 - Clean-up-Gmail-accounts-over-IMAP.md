---
id: TASK-241
title: Clean up Gmail accounts over IMAP
status: To Do
assignee: []
created_date: '2026-12-31 20:52'
labels:
  - gmail
  - imap
  - cleanup
dependencies: []
references:
  - 'https://developers.google.com/workspace/gmail/imap/imap-extensions'
  - >-
    https://developers.google.com/workspace/gmail/api/reference/rest/v1/ImapSettings
priority: high
type: feature
ordinal: 211000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Cleanup refuses a Gmail account whose source uses IMAP. Its owner must create a Gmail API project, and even after a switch the mail downloaded over IMAP stays held (TASK-237). The maintainer wants Gmail over IMAP to be supported like other sources.

The two reasons for the refusal in docs/archive.md can be replaced by checks:

- A folder-size limit can hide members of a conversation. The documented limits are 1000, 2000, 5000 and 10000 messages, so an All Mail folder of exactly that size may be cut off.
- The account's expunge setting decides what happens to a message that is marked as deleted and expunged. A move to Trash with UID MOVE uses neither step.

Options:

1. Gmail's own conversation IDs (recommended). Work only in All Mail. Search it by X-GM-THRID, then read flags and labels of every member. Hold the message while a member is in Inbox, is a draft or has an unknown state. This is the rule of the Gmail API path. It needs a Gmail branch in imap_cleanup.py with its own tests.
2. The Message-ID, In-Reply-To and References rule of other IMAP servers. Less new code, but it misses replies without these headers, which Gmail's IDs do not depend on. It still needs the All Mail and size checks.
3. Keep the refusal. No new risk, but the owner must use the Gmail API and needs TASK-237.

Checked with a read-only sign-in to a real Gmail account: the server lists X-GM-EXT-1, MOVE, UIDPLUS and SPECIAL-USE, marks one All Mail and one Trash folder, and finds a message in All Mail by its X-GM-THRID.

Not checked: a conversation with several members, the label Gmail reports for a draft, and what UID MOVE to Trash does to the other labels of a message. Google does not document the last one. It needs one real message, which the maintainer must approve.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The maintainer has chosen an option, and the choice is recorded here
- [ ] #2 One approved message moved with UID MOVE to Gmail Trash is gone from All Mail and Inbox, is present in Trash with the same X-GM-MSGID, and the result is recorded without account details
- [ ] #3 A message is held while any member of its Gmail conversation is in Inbox, is a draft, is scheduled or has an unknown label, and is released when only Sent and filed members remain
- [ ] #4 Cleanup holds everything with a reason when All Mail is not shown in IMAP or its size equals a documented folder-size limit
- [ ] #5 Gmail cleanup never sets the Deleted flag and never expunges
- [ ] #6 Mail saved earlier under a label folder is matched to its All Mail copy by X-GM-MSGID and full contents, or stays held with a reason
- [ ] #7 Preview changes nothing, and apply needs allow_cleanup on the source
- [ ] #8 README, docs/archive.md and docs/philosophy.md no longer say that Gmail over IMAP is refused
<!-- AC:END -->
