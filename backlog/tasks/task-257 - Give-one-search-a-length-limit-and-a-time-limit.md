---
id: TASK-257
title: Give one search a length limit and a time limit
status: Done
assignee: []
created_date: '2027-01-01 17:47'
updated_date: '2027-01-02 05:20'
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
- [x] #1 A query over a stated length or a stated number of terms is refused with a message that says why, in the reader, the command line and the MCP tools
- [x] #2 A search that runs longer than a stated time is stopped, and the caller is told that it was stopped
- [x] #3 The 152-character query from the audit ends within the time limit on a synthetic index
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Limits: 5,000 characters, 400 terms (operators and parentheses do not count) and 15 seconds per search. parse_query refuses a longer query, so ownmail export refuses it too; export has no time limit. ownmail/search_limit.py stops the index reads of one search with a SQLite progress handler, which is removed when the search ends. Index rebuilds open their own connections and are never stopped.

Measured on a synthetic index of 60,000 messages (223 MB, local SSD):
- One or two words: under 0.01 s. One one-letter prefix: 0.2 s by date, 0.5 s by relevance.
- 300 words joined by OR (3,402 characters): 0.2 s by date, 4.4 s by relevance. 400 words: 1.1 s by date, 7.9 s by relevance.
- The 152-character query from the audit: 3.9 s by date, 6.6 s by relevance and as conversations. It was faster here than in the audit; on a slower computer the time limit stops it.
- The audit query four times over (620 characters): 10.8 s by date; by relevance it took 34 s without the limit and is stopped at 15.0 s with it.
- 400 one-letter prefixes joined by OR, 400 excluded prefixes, and 11 groups of 26 prefixes: stopped after 15.0 to 15.1 s.

JSON and MCP report the time limit with the new code search_stopped. A spelling suggestion gets only the time that the search left, and the page does without it when that runs out. Opening the Active cache and checking which Active messages are archived read whole files and do not depend on the query, so they come before the limit starts.
<!-- SECTION:NOTES:END -->
