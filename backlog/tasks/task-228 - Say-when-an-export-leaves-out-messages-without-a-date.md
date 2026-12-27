---
id: TASK-228
title: Say when an export leaves out messages without a date
status: To Do
assignee: []
created_date: '2026-12-27 00:26'
labels:
  - export
dependencies: []
priority: low
ordinal: 198000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Since TASK-216, search includes messages whose date ownmail could not read, but mbox and PDF export still leave them out. The README says so; the command and the web interface do not. The count that a search shows can therefore be larger than the exported file.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An export includes the undated messages, or says how many it left out
- [ ] #2 Tests cover mbox and PDF export of a search with an undated message
<!-- AC:END -->
