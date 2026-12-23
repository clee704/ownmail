---
id: TASK-201
title: Limit CI permissions and require a fixed Starlette
status: Done
assignee: []
created_date: '2026-12-23 22:10'
updated_date: '2026-12-23 22:10'
labels:
  - chore
  - security
dependencies: []
priority: low
ordinal: 174000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Both workflows ran with the repository's default token permissions. The mcp extra also accepted Starlette versions that do not apply the size limits of request.form() to URL-encoded forms, which the MCP SDK's OAuth routes read.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Both workflows declare read-only access to the repository
- [x] #2 The mcp extra requires Starlette 1.3.1 or later
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Starlette was already required by the MCP SDK, so this adds no dependency.
<!-- SECTION:NOTES:END -->
