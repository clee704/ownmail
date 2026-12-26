---
id: TASK-215
title: Support an optional shared runner for full pytest sessions
status: Done
assignee:
  - '@codex'
created_date: '2026-12-26 08:00'
updated_date: '2026-12-26 08:13'
labels: []
dependencies: []
ordinal: 186000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Allow developers to coordinate expensive test sessions across worktrees and run portable tests on another machine. Keep ordinary pytest and CI unchanged without local configuration.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The full gate consults a local opt-in runner and propagates failures. Focused tests and unconfigured installations retain ordinary pytest behavior.
- [x] #2 Exercise the full gate and document smoke tests, enabling and disabling the runner.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Base af169d7. Add a repository-local opt-in for the standard full-suite invocations, separate from the push hook selection in TASK-214. Test forwarding, bypass, exit status and coverage with the configured runner. Keep all other calls on the existing path.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Validated configured and unconfigured runs, focused selection, argument forwarding and a nonzero runner status in a disposable repository. The focused tests passed. The full pre-push gate passed with 97% combined coverage. The runner is optional and managed outside the repository.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Full pytest invocations can use a local runner, shared across worktrees. Focused tests remain direct. Added a regression test and documented the quick check and rollback.
<!-- SECTION:FINAL_SUMMARY:END -->
