---
id: TASK-159.3
title: OAuth authorization server and public serving for the MCP server
status: In Progress
assignee: []
created_date: '2026-12-11 05:46'
updated_date: '2026-12-22 10:29'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Review base: aef5321.

1. Signed browser-held state replaces the shared ceremony table, so requests from strangers cannot evict the owner's ceremony. Pending approvals use the same mechanism.
2. Extend the auth store (user_version 2) with clients, grants and tokens. Codes, access and refresh tokens are stored as SHA-256 digests. A code or refresh token presented twice ends its grant.
3. OAuth provider for the SDK, a passkey approval page at /passkey/approve that names the redirect host, and ownmail mcp revoke.
4. serve --public-url: bearer gate on /mcp, public Host only, and no host paths in tool results. Loopback mode keeps the CLI JSON unchanged.
5. Tests against the SDK client and Chromium, README setup, then a PR. AC #5 needs the maintainer.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Before public serving: read_message returns original.uri as the server's absolute file URI, and unavailable errors copy OSError text with absolute paths, so a remote client sees the host's login name and archive layout and gets a URI it cannot open. TASK-159.1 AC #2 requires the CLI JSON byte for byte, so dropping or relativizing these for MCP needs that criterion amended. Found in the PR #4 review.

read_thread entries come from the same decoder as read_message (TASK-159.4), so they carry the same original.uri and OSError text, and one fix covers both.

Before public serving: the passkey routes keep at most 100 pending ceremonies in one shared table and evict the oldest live one, so anyone who can reach /passkey can send sign-in option requests until the owner's enrollment or sign-in ceremony is gone. The OAuth consent step will use this ceremony on a public URL, so it needs per-client limits or ceremonies that do not compete for one table. Found in the PR #5 review.
<!-- SECTION:NOTES:END -->
