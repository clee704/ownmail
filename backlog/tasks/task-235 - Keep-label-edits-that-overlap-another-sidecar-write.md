---
id: TASK-235
title: Keep label edits that overlap another sidecar write
status: To Do
assignee: []
created_date: '2026-12-30 22:38'
labels:
  - storage
dependencies: []
priority: low
type: bug
ordinal: 205000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A label edit in the web interface, relabel, rebuild --only sidecars and prepare-cleanup each read a sidecar, change it and replace the file without a shared lock. When two of them handle the same message at the same moment, the later write restores what it had read and the other change is lost. A move to Trash at that moment can leave a sidecar without its message.

The window is a few file operations for one message. prepare-cleanup reads the labels again right before it writes, which narrows the window but does not close it.

Found by reading the code in the TASK-232 review; not reproduced.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Two overlapping writes to one sidecar keep both the label edit and the other metadata
- [ ] #2 A long command does not block label edits for its whole run
<!-- AC:END -->
