---
id: TASK-239
title: Recognize localized IMAP folder names with non-ASCII letters
status: Done
assignee: []
created_date: '2026-12-31 05:13'
updated_date: '2026-12-31 20:59'
labels:
  - imap
  - roles
dependencies: []
priority: medium
type: bug
ordinal: 209000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The names in ownmail/roles.py (Entwürfe, Unerwünscht, 임시보관함) find the role of a folder that has no special-use attribute. An IMAP server sends such a name in modified UTF-7, for example Entw&APw-rfe, and ownmail compares it without decoding. The role is therefore never found for a name with a non-ASCII letter.

Effects on a server that does not mark its folders: mail in a localized Drafts folder is archived as finished mail unless it has the \Draft flag, and mail in a localized Spam or Trash folder is downloaded instead of excluded. Server cleanup refuses a server without a recognized Drafts folder, but it can miss drafts in a second one with such a name.

Reproduced with role_for_imap_folder('Entw&APw-rfe'), which returns None. Found in the TASK-236 review.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A folder whose decoded name is in the table gets its role in downloads, the Active view and server cleanup
- [x] #2 Commands to the server and saved message IDs keep the name as the server sent it
- [x] #3 A name that is not valid modified UTF-7 is compared as it is
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
roles.role_for_imap_folder decodes the last level of the name before it looks in the table. Stored labels use the same function, so role: searches, the sidebar and reconcile also recognize mail archived earlier from such a folder. reconcile can therefore report mail from a localized Spam or Trash folder, and moves it only with --apply. Only the lookup decodes the name; server commands, message IDs and labels keep it as the server sent it. The Active view and cleanup test uses a second Drafts folder with an encoded name.
<!-- SECTION:NOTES:END -->
