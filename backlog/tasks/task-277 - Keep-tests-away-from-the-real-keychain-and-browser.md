---
id: TASK-277
title: Keep tests away from the real keychain and browser
status: In Progress
assignee: []
created_date: '2027-01-02 05:41'
updated_date: '2027-01-02 05:41'
labels: []
dependencies: []
ordinal: 245000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A test that reaches the real Gmail sign-in reads the saved credentials of the person who runs it and opens a Google consent page. One test did this until TASK-261 removed it. Nothing stops the next one: with no override, keyring picks the system keychain, and the sign-in opens the default browser.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Under pytest, keyring finds no store unless a test sets one, also in processes that a test starts
- [x] #2 A test that opens a browser without a mock fails and says why
- [ ] #3 The full suite passes
<!-- AC:END -->
