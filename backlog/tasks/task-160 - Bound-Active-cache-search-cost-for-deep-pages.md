---
id: TASK-160
title: Bound Active-cache search cost for deep pages
status: Done
assignee: []
created_date: '2026-12-11 21:56'
updated_date: '2026-12-22 12:08'
labels:
  - performance
dependencies: []
priority: low
ordinal: 133000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
With an Active cache, active_search.search widens each index query to offset + limit + len(links) rows at offset 0 and fetches them all, and each new read-only view re-reads and hashes every cached Active payload. A request with limit 1 and a large offset therefore loads about offset rows from each index. search --json and the MCP tools both pay this, and concurrent MCP calls repeat it independently. Found in the PR #4 review.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A deep-offset search with an Active cache reads a bounded number of rows from each index
- [x] #2 Active-first ordering and pagination tests in tests/test_active_search.py still pass
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Read Active matches first: linked archive copies and the Active index, both bounded by the cache size.
2. Page the remaining archive matches in SQL, past the Active results, so Python loads at most one page of them.
3. Order both by e.email_date and test labels without a join, so that SQL order and row counts match the merged order.
4. Compare every page with the previous implementation on random synthetic data, and time deep pages before and after.
No schema or index change.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The cause still held. Active matches come first in every page, so search now reads them alone: linked archive copies and Active index matches, both capped by the cache size. SQL then skips to the page among the remaining archive matches, so Python loads at most one page of those. No schema or index change was needed.

SQLite still steps over the skipped archive rows, as it does for any offset, so a deep page costs more than the first. Avoiding that would need a cursor in place of the offset.

Comparison with the previous code on 20 random synthetic archives, with linked and Active-only mail, tied and missing dates, 22 queries and all three sorts: 17,899 pages were identical, 5,767 of them not empty.

At offset 4,500 of 5,000 synthetic messages with 120 cached, a one-row page loads 141 rows instead of 4,661. Median time fell from 29 to 26 ms by date and from 39 to 32 ms by relevance. Most of the remaining time checks the cached message paths. At offset 39,000 of 40,000 with 10 cached, a 50-row page fell from 174 to 124 ms.

One deliberate difference: when an email has labels that differ only in case, or its label rows hold an outdated date, the previous code returned label pages that disagreed with its own unpaged list. Pages now match that list. A label search does this without a join, and measured no slower. Export uses the same ordered query, so such an email is also listed once there.

Not changed: each new read-only view still reads and hashes every cached message. That check is what lets the view refuse a changed cache, and its cost depends on the cache size rather than the offset.
<!-- SECTION:NOTES:END -->
