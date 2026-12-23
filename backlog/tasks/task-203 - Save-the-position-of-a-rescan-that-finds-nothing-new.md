---
id: TASK-203
title: Save the position of a rescan that finds nothing new
status: Done
assignee: []
created_date: '2026-12-23 22:50'
updated_date: '2026-12-23 22:50'
labels:
  - bug
dependencies: []
priority: medium
ordinal: 176000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
After a download filter changes, the next run scans the whole mailbox. If it finds nothing new, it keeps the old scan position with the old filter, so every later run scans the whole mailbox again.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A full scan that finds nothing new replaces the stored scan position, whatever was stored before
<!-- AC:END -->
