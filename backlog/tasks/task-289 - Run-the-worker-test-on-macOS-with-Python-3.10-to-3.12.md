---
id: TASK-289
title: Run the worker test on macOS with Python 3.10 to 3.12
status: To Do
assignee: []
created_date: '2027-01-02 07:05'
labels:
  - tests
dependencies: []
priority: low
type: chore
ordinal: 257000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
test_a_worker_that_dies_after_its_answer_does_not_cost_the_next_attachment calls os.waitid, which Python has on macOS only since 3.13. The test fails there with older versions. CI runs on Linux, so it does not show this.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The test passes, or is skipped with a reason, on macOS with Python 3.10 to 3.12
<!-- AC:END -->
