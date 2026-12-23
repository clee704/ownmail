---
id: TASK-188
title: Let the sanitizer worker start on a busy computer
status: Done
assignee: []
created_date: '2026-12-23 18:03'
updated_date: '2026-12-23 18:09'
labels:
  - bug
dependencies: []
priority: medium
ordinal: 161000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
ownmail serve gives the sanitizer's Node.js worker 5 seconds to start, the same limit as for sanitizing one message, and refuses to start when that passes. The worker normally needs well under a second, but on a computer under heavy load it can need longer. Confirmed on a live server: a restart during a full test run failed ten times in a row over three minutes with "The sanitizer worker did not become ready within 5 seconds", until the load ended.

A restart of the worker while the server runs has the same limit. If that restart fails, nothing tries again, and the server shows every HTML message as escaped source until someone restarts it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A worker that needs longer than the response limit to start is used once it is ready
- [x] #2 A worker that never becomes ready still ends in an error within a fixed time
- [x] #3 The limit for sanitizing one message stays 5 seconds
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Cause: on a busy Mac the worker starts much more slowly in a launchd service than from a terminal. While the test suite ran, it took 6 to 10 seconds under launchd, and 1 to 2 seconds from a shell at the same time. With the new limit every one of those starts succeeded.

Decisions:
- The worker gets 60 seconds to start. The limit for sanitizing one message stays 5 seconds.
- A restart while the server runs gets the same 60 seconds. Other messages wait for it, but a failed restart would leave every HTML message as escaped source until the server is restarted.
- test_silent_startup_has_a_positive_deadline now shortens the new limit, because the response limit no longer applies to starting.
<!-- SECTION:NOTES:END -->
