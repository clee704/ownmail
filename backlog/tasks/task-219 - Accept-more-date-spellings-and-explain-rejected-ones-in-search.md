---
id: TASK-219
title: Accept more date spellings and explain rejected ones in search
status: To Do
assignee: []
created_date: '2026-12-26 09:17'
labels:
  - search
dependencies: []
priority: low
ordinal: 190000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
after:2024/1/1 and after:04/16/2004 are rejected with 'Invalid date format', and the message does not name an accepted format. Gmail accepts both spellings.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 after:, before: and the other date filters accept a year-first date without leading zeros
- [ ] #2 A month-first date is accepted as in Gmail, or the error names an accepted format
<!-- AC:END -->
