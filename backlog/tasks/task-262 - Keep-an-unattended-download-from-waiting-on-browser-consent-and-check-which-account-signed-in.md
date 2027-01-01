---
id: TASK-262
title: >-
  Keep an unattended download from waiting on browser consent, and check which
  account signed in
status: To Do
assignee: []
created_date: '2027-01-01 17:47'
labels:
  - security
  - gmail
  - downloads
dependencies: []
priority: low
type: bug
ordinal: 230000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the security audit of 2027-01-01 (secrets 4, 5). Needs sign-off from the maintainer because it changes the Gmail sign-in flow, and it lands through a pull request.

When a token renewal fails for any reason, also a network error, the Gmail provider discards the token and starts browser consent (`ownmail/providers/gmail.py:324-326`). `run_local_server` is called without a time limit (`ownmail/providers/gmail.py:379-381`). A download started by `serve` or by a schedule then waits for a browser that nobody sees, and it holds the download lock, so later downloads report that one is already running. The endless wait is library behavior that the reviewer did not run.

The same lines save the token under the configured account straight after the flow. Nothing compares the account that signed in with the configured one, although the cleanup sign-in does. A wrong choice in the browser files the mail of one account under the name of another.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Without a terminal, a failed token renewal ends the download with the `authentication` reason and opens no browser consent
- [ ] #2 A network error during renewal is reported as a network error, and the stored token stays
- [ ] #3 The consent flow ends after a stated time
- [ ] #4 A sign-in by an account other than the configured one is refused, and its token is not saved
<!-- AC:END -->
