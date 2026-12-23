---
id: TASK-190
title: Stop asking for a message deleted before it was archived
status: Done
assignee: []
created_date: '2026-12-23 18:45'
updated_date: '2026-12-23 19:01'
labels:
  - bug
dependencies: []
priority: medium
ordinal: 163000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Gmail over IMAP: mail is held back while it sits in the inbox and downloaded once it is filed. A message deleted from the inbox before that also disappears from the list of held messages, so ownmail treats it as filed and asks for it. All Mail no longer has it, the download fails, and a failed run does not save the state that would forget it. Every later run fails the same way and Settings keeps showing that some messages could not be downloaded. Confirmed against a real archive.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A held message that All Mail no longer lists is not requested, and the run saves its state
- [x] #2 A held message that was filed is still downloaded
- [x] #3 If All Mail cannot be listed, no held message is forgotten
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Before asking for messages that left the held set, the provider lists All Mail and drops the ones that are no longer there. If the listing fails, the run stops with an error and keeps the state, so a held message is never forgotten by accident. Checked read-only against a real account that had the problem. The Gmail API path already skips a message that no longer exists.
<!-- SECTION:NOTES:END -->
