---
id: TASK-189
title: Stop printing debug output for every search
status: Done
assignee: []
created_date: '2026-12-23 18:36'
updated_date: '2026-12-23 19:01'
labels:
  - bug
dependencies: []
priority: medium
ordinal: 162000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Every search prints debug lines to standard output: the parsed search terms, the SQL with its parameters, and timings. Nothing turns this off. It clutters the output of `ownmail search`, and `ownmail serve` and `ownmail mcp serve` write the terms and parameters of every search to whatever log their output goes to. The web server's access log still records each request's address, which includes the query; that is a separate, ordinary log line. The lines were left behind by an old performance change.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 ownmail search prints only its results
- [x] #2 A search in the web interface or through MCP no longer prints its parsed terms, SQL or parameters
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Removed the prints and the timing code from the search function. The line that reports a full-text syntax error stays. Three tests expected the debug output itself, so those expectations were removed; the command line and the web interface report a query that cannot be parsed on their own.
<!-- SECTION:NOTES:END -->
