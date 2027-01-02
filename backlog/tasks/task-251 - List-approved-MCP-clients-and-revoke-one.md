---
id: TASK-251
title: List approved MCP clients and revoke one
status: Done
assignee: []
created_date: '2027-01-01 17:46'
updated_date: '2027-01-02 05:54'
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
- [x] #1 A command lists each approved client with an ID, its redirect host, the approval time and the last use, and marks a name that the client chose itself as supplied by the client
- [x] #2 A command ends one client by ID: its tokens stop working and the other clients keep theirs
- [x] #3 `ownmail mcp revoke` still ends every client
- [x] #4 The server logs one line for each approval, with the redirect host and without any secret
- [x] #5 `passkey remove` and `passkey reset` say that approved clients stay connected and name the revoke command
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Commands: `ownmail mcp clients` lists, `ownmail mcp revoke ID` ends one client, `ownmail mcp revoke` ends all.

ID: the number of the client's first approval. The numbers only grow, so a number never names another client later, and they are unrelated to any secret. A later approval of the same client is the same row; its number, which the server logs, also works with `revoke`.

Schema: `grants` gains `approved` and `last_used`, both nullable. The version of the store stays 2, because earlier releases accept only that and name the columns that they read and write. The columns are added when the OAuth code or the list first needs them; a loopback server that cannot write to the store never tries. Checked with the code of the release before this change: it opened a store that this code had upgraded and used, kept its passkeys, tokens and renewals, approved a new client, and revoked. That client then shows an unknown approval time here.

Last use: written at most once in five minutes for each approval, and with every token renewal. If the store is busy, the request is answered and a later one records the use.

After review: the last use is written in a transaction of its own after the token check, so neither a busy reader nor a busy writer can fail a request, also on a store that still lacks the columns. The approval time is that of the newest approval, and `unknown` if an earlier release made it. `mcp clients` escapes characters that the output cannot encode. A closed or broken log no longer stops the answer to an approval.
<!-- SECTION:NOTES:END -->
