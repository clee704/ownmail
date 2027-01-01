---
id: TASK-257
title: Give one search a length limit and a time limit
status: To Do
assignee: []
created_date: '2027-01-01 17:47'
labels:
  - security
  - search
dependencies: []
priority: low
type: bug
ordinal: 225000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the security audit of 2027-01-01 (storage S6). `parse_query` accepts a query of any length (`ownmail/query.py:642`), and the search runs in SQLite until it ends (`ownmail/database.py:1195`). No progress handler or interrupt exists, and nothing cancels a search when the client leaves.

Measured on a synthetic index of 60,000 messages: 26 one-letter prefixes joined by OR (152 characters) took 12.6 s sorted by date and 21.2 s by relevance. The same prefixes four times over (620 characters) took 49 s. A signed-in browser or an approved MCP client can so hold a worker for a minute with a short request.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A query over a stated length or a stated number of terms is refused with a message that says why, in the reader, the command line and the MCP tools
- [ ] #2 A search that runs longer than a stated time is stopped, and the caller is told that it was stopped
- [ ] #3 The 152-character query from the audit ends within the time limit on a synthetic index
<!-- AC:END -->
