---
id: TASK-258
title: >-
  Limit anonymous load on the public MCP endpoints and the size of one tool
  result
status: To Do
assignee: []
created_date: '2027-01-01 17:47'
labels:
  - security
  - mcp
dependencies: []
priority: low
type: bug
ordinal: 226000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the security audit of 2027-01-01 (mcp F2, F4). Availability only; nothing is disclosed.

- `POST /register` needs no credentials and has no rate limit. Each call commits a write and a trim (`ownmail/mcp_oauth.py:131-132`). At the measured 110 registrations a second the client table turns over in about 90 seconds. A client that has a secret and still waits for approval is then gone.
- The store is opened for every HTTP request of a public server (`ownmail/mcp_webauthn.py:34-36`), with synchronous SQLite calls on the event loop and a busy timeout of one second (`ownmail/mcp_passkeys.py:153`). While another connection holds the write lock, every request waits a second and no other request is served. The reader and the command line use the same store, so a flood may also make a web sign-in or `ownmail mcp revoke` fail (not reproduced).
- An anonymous OAuth request may make the server hold a body of up to 4 MiB.
- One thread page can hold 500 messages (`ownmail/search_json.py:20`) of 100,000 characters each (`ownmail/read_json.py:11`), about 50 MB of JSON built in memory.

TASK-257 covers the cost of one search, and TASK-252 lets the owner refuse unknown clients at registration.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Registrations above a stated rate are refused, and clients that are already approved keep working meanwhile
- [ ] #2 While another connection holds the write lock of the store, a request that does not need the store is answered without waiting
- [ ] #3 The body of a registration request is limited to a few KiB
- [ ] #4 One thread page has a limit on its total characters, and the result says when messages were cut or left out
- [ ] #5 `ownmail mcp revoke` succeeds while registrations arrive at the measured rate
<!-- AC:END -->
