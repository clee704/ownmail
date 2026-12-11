---
id: TASK-160
title: Bound Active-cache search cost for deep pages
status: To Do
assignee: []
created_date: '2026-12-11 21:56'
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
- [ ] #1 A deep-offset search with an Active cache reads a bounded number of rows from each index
- [ ] #2 Active-first ordering and pagination tests in tests/test_active_search.py still pass
<!-- AC:END -->
