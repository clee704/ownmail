---
id: TASK-259
title: Harden the MCP store and routes
status: Done
assignee: []
created_date: '2027-01-01 17:47'
updated_date: '2027-01-02 04:59'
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
- [x] #1 A store that group or others can read is refused, or repaired with a warning
- [x] #2 `/authorize` and `/.well-known/oauth-authorization-server` each have exactly one route, and a test checks it
- [x] #3 Registration of a client with a secret is refused, or doc-12 says that client secrets are stored as issued
- [x] #4 The lifetime of a signed approval includes time that the host slept
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
- Mode: if the user that runs ownmail owns the store, ownmail removes the access of group and others and prints a warning. If another user owns it, the store is refused and the command line gives the reason. This applies to the web reader too, because it opens the same store. A store with an open mode on a read-only file system is also refused, because it cannot be repaired.
- Routes: ownmail's routes replace the SDK's for the same paths. The test lists every path of the public server, so a path that a later SDK adds fails it.
- Criterion 3: doc-12 now says that client secrets are stored as issued. Registration with a secret stays allowed, because the SDK gives one to every client that does not ask for none, and refusing it could break real connectors.
- Clock: CLOCK_BOOTTIME on Linux and CLOCK_MONOTONIC_RAW on macOS, both through time.clock_gettime(). They count during sleep and ignore changes of the wall clock. time.monotonic() stops during sleep on both systems. On Linux CLOCK_MONOTONIC_RAW stops too, so the boot clock comes first. This rests on the systems' documentation and on tests that move only the clock in question; no host was put to sleep.
<!-- SECTION:NOTES:END -->
