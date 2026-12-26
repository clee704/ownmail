---
id: TASK-214
title: Skip the push test suite when only notes change
status: Done
assignee: []
created_date: '2026-12-26 07:58'
updated_date: '2026-12-26 07:59'
labels:
  - testing
dependencies: []
priority: medium
ordinal: 186000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The pre-push hook runs the whole suite on every push. Many commits change only the backlog, which no test reads, and AGENTS.md has agents run the same gate by hand right before the push repeats it. Skip the suite for pushes that cannot affect it and stop the double run, without weakening the gate for code.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A push that changes only backlog/, docs/ or Markdown files skips pytest
- [x] #2 A push with any other change, including fixtures and mixed pushes, runs the full suite with the coverage gate
- [x] #3 A run by hand and an unknown ref run the full suite
- [x] #4 AGENTS.md no longer asks for a full run by hand before a push
- [x] #5 CONTRIBUTING.md and .pre-commit-config.yaml state the skip rule and a measured run time
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The skip is a condition in the hook's entry. A `files:` filter was rejected: the global exclude hides tests/fixtures/ from hooks, and deleted files are not listed, so such a filter could skip the suite wrongly.

Verified with a failing stand-in for pytest, through pre-commit with real commit ranges: a notes-only push skipped it; a code push, a push touching fixtures, a mixed push, a run by hand and an unknown ref all ran it.

Measured full suite on an otherwise idle 12-thread Linux machine: 100s; 58s with temporary files in memory (TMPDIR=/dev/shm), because test setup waits for disk syncs; 56s with NODE_COMPILE_CACHE as well. The Node cache was not adopted for a 2s gain. On a laptop shared with other test runs the suite took 290s, mostly from competing for CPU.

On Ubuntu with restricted user namespaces the PDF export tests fail unless Chromium's sandbox is allowed, as CI does.
<!-- SECTION:NOTES:END -->
