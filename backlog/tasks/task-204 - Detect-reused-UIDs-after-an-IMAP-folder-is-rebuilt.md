---
id: TASK-204
title: Detect reused UIDs after an IMAP folder is rebuilt
status: Done
assignee: []
created_date: '2026-12-23 22:50'
updated_date: '2026-12-26 07:30'
labels:
  - bug
dependencies: []
priority: medium
ordinal: 177000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The archive identifies an IMAP message by folder and UID. When a server rebuilds a folder, it changes UIDVALIDITY and can give the UID of an archived message to a different one. The rescan then takes the new message for the archived one, skips it, and stores a position past it. Found in the review of TASK-195 and reproduced with a fake server.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 After UIDVALIDITY changes, a message that has the UID of an archived message with other contents is archived
- [x] #2 A message that is already archived is not archived again under its new UID
- [x] #3 Provider IDs of messages that are already archived do not change
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
In a folder whose UIDVALIDITY changed, new messages get the ID folder:uid@uidvalidity. The IDs of archived messages stay as they are. The archive records which UIDVALIDITY the short IDs of each folder belong to. The record is a separate entry in the existing sync_state table, written before the first download, so it survives interrupted runs, reset-sync-state and verify --fix. The first download, reset-sync-state or verify --fix after the update takes it from the stored position and saves it before that position is replaced or deleted.

After a rebuild, the first run downloads the folder again and compares contents by hash. Each message that is already archived is recorded with its new ID, so an interrupted or failed run does not download it again. The record counts only while the archive still has a message with that hash.

relabel and sync-check use the same IDs, so relabel no longer gives a message the labels of another one that took over its UID. Server cleanup does not use these IDs: only the Gmail API provider can move mail to the trash.

Rejected: putting the UIDVALIDITY into every new ID. The next full scan would download each existing IMAP archive again.

Limits:
- A folder that was rebuilt before this update has short IDs from both versions of the folder. Mail that a short ID hides there is still skipped.
- A rebuild between an earlier version's unfinished first download and the update is not detected, because no UIDVALIDITY was stored.
- If the server changes the bytes of a message during the rebuild, the message is archived a second time.
- After a rebuild, sync-check lists messages that are archived under their old ID as missing.

Tested with a fake server only.

Review fixes: an archive from an earlier version did not save the record until a scan found a new folder, so the next stored position replaced the only trace of the old UIDVALIDITY. Mail that then reused a UID was lost. Each scan now also deletes the records of copies that belong to an earlier UIDVALIDITY of a folder, so they do not add up with each rebuild.

More limits:
- If a server changes UIDVALIDITY in every session, each run downloads its folders again. Before this task, such runs downloaded nothing but could miss mail. Message-ID, headers and size do not prove that two messages are equal, so the download stays.
- If a server sends no UIDVALIDITY in the run after a rebuild, mail with a reused UID is still skipped, as before this task.
<!-- SECTION:NOTES:END -->
