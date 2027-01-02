---
id: TASK-258
title: >-
  Limit anonymous load on the public MCP endpoints and the size of one tool
  result
status: Done
assignee: []
created_date: '2027-01-01 17:47'
updated_date: '2027-01-02 04:49'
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
- [x] #1 Registrations above a stated rate are refused, and clients that are already approved keep working meanwhile
- [x] #2 While another connection holds the write lock of the store, a request that does not need the store is answered without waiting
- [x] #3 The body of a registration request is limited to a few KiB
- [x] #4 One thread page has a limit on its total characters, and the result says when messages were cut or left out
- [x] #5 `ownmail mcp revoke` succeeds while registrations arrive at the measured rate
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Limits and reasons:
- Registration: 5 a second after a burst of 20, for all callers together. Behind a proxy or tunnel every request can come from loopback, and ownmail trusts no forwarded-for header. At 5 a second strangers need over 30 minutes to fill the table of 10,000 unapproved clients, longer than the 10 minutes of an approval. Other endpoints have no rate limit, so registered clients keep working. The cost: during a flood a new client competes for the 5 slots and may have to retry. TASK-252 addresses who may register.
- Registration body: 8 KiB, twice the 4,096 characters of metadata that are kept. /authorize, /token and /revoke: 64 KiB, the limit of the passkey endpoints.
- Thread page: 500,000 characters of JSON, five times the default page. The page ends before the message that would pass the limit, sets size_limited and names that message in next_offset. A message that is over the limit alone gets a too_large error in its place, so paging always advances.
- Host commands wait 10 seconds for the store lock. Servers still give up after 1 second.

Store calls of the public server run on worker threads, so a wait for the lock no longer stops the event loop. The guard of the public server now checks only that the store exists, and handlers open it when they need it. With a missing store every request still gets 503. With a locked or unreadable store, the metadata and a request without a token are answered, and requests that need the store get 503. A loopback server with a store still checks it for every request, now on a worker thread.

Criterion 5 measured with a real server on loopback and a synthetic store: 105 registrations a second arrived, 8 of 8 revoke commands succeeded in under 0.4 seconds each, and the slowest of 50 metadata requests took 1 ms.
<!-- SECTION:NOTES:END -->
