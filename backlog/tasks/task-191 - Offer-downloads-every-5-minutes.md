---
id: TASK-191
title: Offer downloads every 5 minutes
status: Done
assignee: []
created_date: '2026-12-23 18:45'
updated_date: '2026-12-23 19:01'
labels:
  - enhancement
dependencies: []
priority: medium
ordinal: 164000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The shortest interval in Settings is 15 minutes, so new mail can take more than 15 minutes to appear in search. A run over several accounts takes about a minute, and runs cannot overlap because the interval starts when a run ends.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Settings offers 5 minutes, and the choice survives a server restart
- [x] #2 The README lists the new interval
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Added 5 minutes to the choices. The default is unchanged.
<!-- SECTION:NOTES:END -->
