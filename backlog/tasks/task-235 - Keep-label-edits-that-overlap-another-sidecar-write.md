---
id: TASK-235
title: Keep label edits that overlap another sidecar write
status: Done
assignee: []
created_date: '2026-12-30 22:38'
updated_date: '2027-01-02 04:56'
labels:
  - storage
dependencies: []
priority: low
type: bug
ordinal: 205000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A label edit in the web interface, relabel, rebuild --sidecars-only and prepare-cleanup each read a sidecar, change it and replace the file without a shared lock. When two of them handle the same message at the same moment, the later write restores what it had read and the other change is lost. A move to Trash at that moment can leave a sidecar without its message.

The window is a few file operations for one message. prepare-cleanup reads the labels again right before it writes, which narrows the window but does not close it.

Found by reading the code in the TASK-232 review; not reproduced.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Two overlapping writes to one sidecar keep both the label edit and the other metadata
- [x] #2 A long command does not block label edits for its whole run
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Every read-change-write of a sidecar holds SidecarLock: label edits, rebuild --sidecars-only, relabel, update-labels and prepare-cleanup. Moves to and from Trash and permanent deletion hold it too, so an edit at that moment follows the message or fails, and no sidecar stays behind. A command reads the sidecar again under the lock, so an edit made after its first read is kept. A message that moved since the command listed it is reported and skipped.

Design: one lock file, .sidecar.lock, at the archive root, held for one message at a time. The alternative was a lock on each message file. One file is simpler: it needs no write access to mail files, works on Windows, where a lock on a mail file would also block its readers, and leaves nothing beside the mail. Two edits of different messages can wait for each other for a few file operations.

Lock order: a holder of the sidecar lock never waits for the database write lock, because relabel, rebuild and Trash take the sidecar lock while they hold that one.

The commands also kept the database write lock for long: update-labels for IMAP for its whole run, relabel until 500 messages had changed. That blocked the index part of a label edit. They now commit every 200 messages, and update-labels for Gmail before each server request.

Limits: the lock covers sidecars. If a label edit and a command change the index of one message in the same instant, the index can keep the older labels until rebuild --sidecars-only. scripts/repair_labels.py takes no lock and still asks to stop other writers. The Windows branch was not run.
<!-- SECTION:NOTES:END -->
