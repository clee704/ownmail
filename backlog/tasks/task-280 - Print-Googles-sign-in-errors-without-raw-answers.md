---
id: TASK-280
title: Print Google's sign-in errors without raw answers
status: To Do
assignee: []
created_date: '2027-01-02 05:57'
labels:
  - bug
dependencies: []
priority: low
ordinal: 248000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-262 reports a refused or unreachable Gmail sign-in with fixed texts. An access token that runs out in the middle of a download is renewed later, inside a request, and an error of that renewal still prints the text of google-auth, which can contain a part of the server's answer. Found during TASK-262.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A renewal that fails during a download is reported with the same texts as one at the start
- [ ] #2 No part of the token endpoint's answer is printed
- [ ] #3 A network error still ends the source so that the next download continues
<!-- AC:END -->
