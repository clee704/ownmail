---
id: TASK-159
title: Read-only MCP server for search and reading over HTTPS
status: In Progress
assignee: []
created_date: '2026-12-11 05:40'
updated_date: '2026-12-11 06:02'
labels:
  - feature
dependencies: []
priority: medium
ordinal: 128000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Let MCP clients search and read the archive, including Claude as a custom connector. Expose read-only MCP tools over Streamable HTTP: search messages, read a message, read a thread, list recent mail. Reuse the bounded JSON search and read paths from TASK-111 and TASK-112 and the read-only index view. Claude reaches custom connectors from Anthropic's cloud, so the endpoint must be publicly reachable over HTTPS or go through an MCP tunnel.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Tools search_messages, read_message, read_thread and list_recent return bounded JSON from read-only indexes
- [ ] #2 No tool writes the archive, index or sidecars
- [ ] #3 Every request without valid credentials is rejected
- [ ] #4 Documented setup for HTTPS exposure and adding the custom connector
- [ ] #5 Tests cover each tool, auth rejection and protocol errors
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decisions so far (2026-12-10): MCP Python SDK as optional extra ownmail[mcp] (approved). SDK 2.3.0 needs Python >=3.10, pulls in starlette, uvicorn, pydantic, pyjwt, httpx2; ships OAuthAuthorizationServerProvider with metadata, DCR, authorize, token and revoke handlers (PKCE S256 handled by the SDK; authorize() returns a URL, so consent can be our own page).

MCP tunnels ruled out: Enterprise-only research preview, needs an org Owner, runs cloudflared and mcp-proxy containers, and does not authenticate requests, so the server still needs its own auth (claude.com/docs/connectors/mcp-tunnels).

Static header auth works on every plan; header names authorization, x-api-key and x-auth-token need no approval; never a query-string token (claude.com/docs/connectors/building/authentication).

OAuth with passkey consent, modeled on beanmanager's sign-in (docs/web-sign-in-design.md there): ownmail has no passkey code yet. Rough size: passkey sign-in port about 1,000 lines plus 1,300 of tests (beanmanager's sizes), OAuth provider storage and refresh rotation about 400 plus 500 of tests, tools and serve command about 300 plus 400. About 3 to 4 sessions plus review. Adds webauthn (STOP) and a new sign-in store file next to the index, never inside ownmail.db.

Pending decision: auth plan. Options: A) phased, tools plus static bearer now, OAuth with passkey later (recommended); B) OAuth with passkey before shipping; C) static bearer only.

Auth plan decided 2026-12-10: OAuth with passkey consent before any public exposure; no interim static token. Design and subtasks in doc-12.

2026-12-10: TASK-159.1 is in PR #4 (feat/mcp-server), awaiting maintainer review because it adds a dependency. Next: TASK-159.2 on a branch from feat/mcp-server or from master after #4 merges. TASK-159.4 waits for PR #3 (TASK-6.1).
<!-- SECTION:NOTES:END -->
