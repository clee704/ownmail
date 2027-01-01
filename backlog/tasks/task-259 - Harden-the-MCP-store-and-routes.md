---
id: TASK-259
title: Harden the MCP store and routes
status: To Do
assignee: []
created_date: '2027-01-01 17:47'
labels:
  - security
  - mcp
dependencies: []
priority: low
type: bug
ordinal: 227000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the security audit of 2027-01-01 (mcp F5, F6, F7, F8). None of these opens mail alone.

- An existing sign-in store is used whatever its mode. It gets `0600` only when it is created (`ownmail/mcp_passkeys.py:144-146`). A store with mode `0644` was accepted in the experiment. TASK-199 refuses such files elsewhere.
- Client secrets are stored as issued (`ownmail/mcp_oauth.py:131-132`). doc-12 says the store keeps only hashes, which is true of tokens. A client that has a secret is also the kind that a flood of registrations can drop (TASK-258).
- ownmail puts its routes in front of the routes of the SDK and leaves those mounted (`ownmail/mcp_server.py:69`), so `/authorize` and the metadata path have two routes each. The first one wins today. A later SDK that adds a method or a path to its own route would expose the handler that ownmail wraps.
- Signed approvals and ceremonies expire by `time.monotonic()` (`ownmail/mcp_state.py:25`, `ownmail/mcp_state.py:37`), which may stop while the host sleeps (suspected, not tested). A ten-minute approval can then live longer.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A store that group or others can read is refused, or repaired with a warning
- [ ] #2 `/authorize` and `/.well-known/oauth-authorization-server` each have exactly one route, and a test checks it
- [ ] #3 Registration of a client with a secret is refused, or doc-12 says that client secrets are stored as issued
- [ ] #4 The lifetime of a signed approval includes time that the host slept
<!-- AC:END -->
