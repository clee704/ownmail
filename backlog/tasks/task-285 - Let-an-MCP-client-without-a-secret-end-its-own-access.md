---
id: TASK-285
title: Let an MCP client without a secret end its own access
status: To Do
assignee: []
created_date: '2027-01-02 07:05'
labels:
  - mcp
dependencies: []
priority: low
type: bug
ordinal: 253000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in TASK-253, then confirmed in the code of the installed MCP SDK. Its handler for /revoke requires the form field client_secret, although the type allows none. A client that has no secret, or sends it in the Authorization header, gets HTTP 400, and its access stays. The server lists client_secret_basic as supported for this address. A user who disconnects ownmail in such a client would expect the access to end. ownmail mcp revoke on the host works.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A client without a secret can end its own grant at /revoke
- [ ] #2 A client that sends its secret in the Authorization header can too
- [ ] #3 A client still cannot end the grant of another client
<!-- AC:END -->
