---
id: TASK-225
title: Accept a trailer without a final newline in the message scan
status: To Do
assignee: []
created_date: '2026-12-26 22:36'
labels: []
dependencies: []
priority: low
type: bug
ordinal: 195000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The commit-msg scan reports the address in a Co-Authored-By trailer as personal data when the trailer is the last line and has no final newline. `git merge -m` passes the message that way, so a merge with such a trailer stops and has to be finished with `git commit`. The trailer allowlist in .gitleaks.toml does accept the line once it ends with a newline.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A message whose last line is an allowed trailer without a newline passes the scan
- [ ] #2 Another address on a last line without a newline is still reported
<!-- AC:END -->
