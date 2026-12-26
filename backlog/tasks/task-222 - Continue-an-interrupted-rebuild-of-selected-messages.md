---
id: TASK-222
title: Continue an interrupted rebuild of selected messages
status: To Do
assignee: []
created_date: '2026-12-26 09:17'
labels:
  - search
dependencies: []
priority: low
ordinal: 193000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the TASK-207 review by reading the code. When `ownmail rebuild --force --pattern` stops early, a later plain `ownmail rebuild` does not continue it, so some selected messages keep their old index entries and nothing says so.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 After an interrupted rebuild with --pattern, the command says how to finish it or a later run continues it
- [ ] #2 A test interrupts the rebuild and checks the remaining messages
<!-- AC:END -->
