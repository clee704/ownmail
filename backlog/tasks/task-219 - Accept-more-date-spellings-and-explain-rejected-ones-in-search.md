---
id: TASK-219
title: Accept more date spellings and explain rejected ones in search
status: Done
assignee: []
created_date: '2026-12-26 09:17'
updated_date: '2026-12-27 00:03'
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
- [x] #1 after:, before: and the other date filters accept a year-first date without leading zeros
- [x] #2 A month-first date is accepted as in Gmail, or the error names an accepted format
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Search accepts 2024/1/1, 2024-1-1 and month-first dates with slashes such as 4/16/2004. Day-first dates are errors: accepting 16/04/2004 would leave 04/05/2004 with two meanings. Dates that do not exist, such as 2024-02-30, are now errors too; before, they were compared as text. Every rejected date gets an error that shows a year-first and a month-first example. The web reader now recognizes all these spellings when it decides whether relevance order applies. Spelling suggestions leave date filters unchanged, and JSON, MCP and export reuse the parser's error, so they needed no change. The --since and --until options of ownmail download are not search filters and still expect YYYY-MM-DD.
<!-- SECTION:NOTES:END -->
