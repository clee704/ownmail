---
id: TASK-159.3
title: OAuth authorization server and public serving for the MCP server
status: In Progress
assignee: []
created_date: '2026-12-11 05:46'
updated_date: '2026-12-22 11:07'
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
- [x] #1 Discovery, DCR, PKCE S256, token and refresh rotation work against the SDK client
- [x] #2 Every /mcp request without a valid token gets 401 with resource_metadata
- [x] #3 revoke ends all tokens and clients
- [x] #4 Setup docs cover HTTPS exposure, the connector, and the untrusted-content warning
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
Host paths: public mode drops original and replaces unavailable, read_failed and search_failed messages; loopback mode still returns the CLI JSON byte for byte, so TASK-159.1 AC #2 stands.

Ceremony eviction: ceremonies and pending approvals are signed browser-held values, so there is no shared table to fill. A challenge is recorded as used only once the caller names an enrolled passkey.

The auth store moves to user_version 2 on first open. It adds clients, grants and tokens and keeps enrolled passkeys. ownmail.db is unchanged.

Watch during the real connector test (AC #5): reuse of a refresh token ends the grant, and Claude's docs do not say whether it can refresh the same token twice at once. If connections drop about an hour after use, check this first. Also unverified against real services: whether Tailscale Funnel passes the original Host header (a 421 in the log means it does not), and whether Claude sends an Origin header (a 403 on /mcp means it does).

Review of b8be9be (gpt-6.3-astra, Fable; Gemini Neon pending) found no way to read mail without an approval. Fixed: approved clients are never evicted by strangers' registrations, refresh responses report the scope the token has, and the approval page no longer counts an unopened enrollment link as a passkey. Dismissed with reasons: the SDK ignores resource at /token, but tokens only work for this server; the SDK needs client_id in the form with Basic auth, and Claude registers without a secret; a refresh token issued to a code-only client is unusable; two server processes on one store are not a supported setup. The SDK requires client_secret at /revoke, so public clients cannot revoke; the README says to use ownmail mcp revoke.

Second review round on 18ca855 (gpt-6.3-astra, Fable) found no new defect; both asked for two test assertions and a softer README sentence, now in. Dismissed: grants keeps one row per approval, and each row needs the owner's passkey. Correction to the note above: a public client can revoke if it sends an empty client_secret field; whether Claude does is unknown.

Pending decision for PR #6: a third review, by a Gemini model, has not run and cannot before 2026-12-26. Options: merge on the two finished reviews (recommended), or wait for it.

After the merge: run a second server process with --public-url, add the tunnel route, then the maintainer enrolls a passkey and adds the connector in Claude (AC #5).
<!-- SECTION:NOTES:END -->
