---
id: TASK-251
title: List approved MCP clients and revoke one
status: To Do
assignee: []
created_date: '2027-01-01 17:46'
labels:
  - security
  - mcp
dependencies: []
priority: high
type: feature
ordinal: 199500
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the security audit of 2027-01-01 (mcp F1, F3). The maintainer named this the top item of the follow-up work.

An approved MCP client keeps its access for as long as it renews its token once in 30 days (`ownmail/mcp_oauth.py:44`). The owner cannot see which clients are approved, when each was approved, or when it last used its access. The server prints nothing when an approval succeeds. `ownmail mcp revoke` ends every client at once (`ownmail/cli.py:1485`, `ownmail/mcp_passkeys.py:316-319`). `passkey remove` and `passkey reset` leave approved clients working (`ownmail/mcp_passkeys.py:306-314`), and `docs/setup.md:381-383` says so in one sentence that is easy to miss. A mistaken approval can therefore stay unnoticed, and ending it disconnects every other client too.

The `grants` table records no approval time and no last use (`ownmail/mcp_passkeys.py:50-58`). Both need new columns in the sign-in store. That is a schema change, so it needs sign-off from the maintainer before any code and lands through a pull request.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A command lists each approved client with an ID, its redirect host, the approval time and the last use, and marks a name that the client chose itself as supplied by the client
- [ ] #2 A command ends one client by ID: its tokens stop working and the other clients keep theirs
- [ ] #3 `ownmail mcp revoke` still ends every client
- [ ] #4 The server logs one line for each approval, with the redirect host and without any secret
- [ ] #5 `passkey remove` and `passkey reset` say that approved clients stay connected and name the revoke command
<!-- AC:END -->
