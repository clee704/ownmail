---
id: TASK-223
title: Select local checks by changed files
status: Done
assignee:
  - '@codex'
created_date: '2026-12-26 16:31'
updated_date: '2026-12-26 16:44'
labels: []
dependencies: []
ordinal: 194000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Reduce repeated full test runs while preserving release checks, CI coverage and outgoing scans.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Documentation, test edits and mapped application changes select progressively broader checks.
- [x] #2 Unknown or broad changes and manual full checks retain the coverage gate.
- [x] #3 Tests verify push ranges, local changes and failure propagation. Contributors and agents can run each tier.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Select tests from a Git range plus staged, unstaged and untracked files, defaulting to full coverage for missing push ranges or unmapped changes. 2. Connect the selector to pre-push while retaining the full manual gate and existing scans. 3. Document the tiers, exercise them with disposable Git fixtures and run the gate.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Added staged, unstaged and untracked change selection, including deleted paths and shared test helpers. The new helper test caught a nonportable word boundary in Git grep. After the fix all eight selector tests passed. The smoke tier passed 280 tests on Linux.

The full hook ran in 183 seconds and propagated seven failures, all in PDF export on the Linux worker. Three renderer tests need a working Chromium sandbox and four interrupt tests timed out. The other tests and all non-pytest hooks passed. Repeat the full gate once the worker supports those cases.

Replaying the previous 100 individual commit diffs against the current tree selected 23 documentation-only checks, 13 focused or impact checks and 64 full checks. This estimates selection for one commit at a time, not push frequency.

The documentation-only hook skipped pytest in 0.1 seconds and ran the outgoing scan. The full all-files pre-push gate passed on d70f807 after the worker fix, with 7,015 tests, 542 subtests and 97% combined coverage.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Local checks now select standalone tests or related suites for small changes. Unclassified changes, releases and CI retain full coverage. Verified with selector regressions, a docs-only push range and the all-files gate.
<!-- SECTION:FINAL_SUMMARY:END -->
