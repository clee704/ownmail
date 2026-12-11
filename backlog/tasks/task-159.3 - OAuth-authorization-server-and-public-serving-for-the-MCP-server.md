---
id: TASK-159.3
title: OAuth authorization server and public serving for the MCP server
status: To Do
assignee: []
created_date: '2026-12-11 05:46'
labels: []
dependencies:
  - TASK-159.2
parent_task_id: TASK-159
ordinal: 131000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Implement the SDK OAuth provider with passkey consent, hashed rotating tokens, the bearer gate on /mcp, --public-url, ownmail mcp revoke, and setup docs for HTTPS exposure and adding the connector. See doc-12.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Discovery, DCR, PKCE S256, token and refresh rotation work against the SDK client
- [ ] #2 Every /mcp request without a valid token gets 401 with resource_metadata
- [ ] #3 revoke ends all tokens and clients
- [ ] #4 Setup docs cover HTTPS exposure, the connector, and the untrusted-content warning
- [ ] #5 Maintainer connected a real Claude custom connector end to end
<!-- AC:END -->
