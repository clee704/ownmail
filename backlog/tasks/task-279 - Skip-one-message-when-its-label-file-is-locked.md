---
id: TASK-279
title: Skip one message when its label file is locked
status: To Do
assignee: []
created_date: '2027-01-02 05:57'
labels:
  - bug
dependencies: []
priority: low
ordinal: 247000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
SidecarLock raises LockHeld when the system refuses the lock on the label files. LockHeld is not an OSError. Three callers of sidecar.update_labels in ownmail/commands.py (label file reconcile, IMAP label update, relabel) catch only OSError and UnreadableSidecar, so one busy lock ends the whole run. In the reader, saving labels answers with status 500 instead of the 503 JSON message. It concerns mainly Windows, where the lock gives up after about ten seconds; on Linux and macOS the lock waits. The missing handlers were read in the code; the Windows case was not reproduced. cleanup_prepare.py takes the same lock and its callers were not checked. Found during TASK-254.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A label file that stays locked skips that message, and the run reports it and goes on
- [ ] #2 Saving labels in the reader while the lock is held answers with the 503 message
- [ ] #3 The callers of cleanup_prepare.py are checked, and fixed if they have the same gap
- [ ] #4 Tests let SidecarLock fail once at each place
<!-- AC:END -->
