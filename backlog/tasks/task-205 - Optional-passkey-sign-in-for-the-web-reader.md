---
id: TASK-205
title: Optional passkey sign-in for the web reader
status: Done
assignee:
  - '@claude'
created_date: '2026-12-25 19:05'
updated_date: '2026-12-25 19:27'
labels:
  - feature
dependencies: []
ordinal: 178000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The web reader has no sign-in of its own. Anyone who can reach its address can read the archive, so a private-network deployment depends on the network alone. The MCP server already enrolls passkeys on the host. Use the same store to give the reader an opt-in sign-in, and serve it through a production WSGI server while it is on.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 With sign-in off, ownmail serve behaves as before
- [x] #2 With sign-in on, every route except the sign-in page and its assets refuses a request without a valid session
- [x] #3 Sessions end on sign-out, on expiry and when their passkey is removed, and survive a restart
- [x] #4 Sign-in refuses to start with a non-loopback bind, the debugger, the reloader or an empty host setting
- [x] #5 Passkey commands work without the MCP extra
- [x] #6 Setup and recovery are documented
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
decision-2 records the design and replaces decision-1. The gate runs right after the Host check and allows a fixed list of endpoints, so a new route is closed until someone adds it to that list and to its test. The WebAuthn code moved out of the MCP server's module, and both servers now use it.

Sessions are rows in the passkey store that hold only the token's digest. Removing a passkey deletes them. The time of last use is written at most once an hour, so the idle limit can end a session up to an hour early.

The first web sign-in creates the sessions table, so an MCP server keeps working with a store that it cannot write to.

An enrollment link has a random query. Links that differ only after the # do not load in a tab that already shows the page.

The MCP server's answers are unchanged except in one case: an answer without its ceremony cookie that also names no valid link or approval request now gets 403 where it got 400 or 401.

Waitress accepts 100 connections and calls the app only after a request has arrived in full, so stalled requests can use them all up without a session. The setup guide has the proxy buffer requests, which prevents this for everyone who comes through it.
<!-- SECTION:NOTES:END -->
