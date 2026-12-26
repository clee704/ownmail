---
id: TASK-223
title: Select local checks by changed files
status: In Progress
assignee:
  - '@codex'
created_date: '2026-12-26 16:31'
updated_date: '2026-12-26 16:35'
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
- [ ] #1 Documentation, test edits and mapped application changes select progressively broader checks.
- [ ] #2 Unknown or broad changes and manual full checks retain the coverage gate.
- [ ] #3 Tests verify push ranges, local changes and failure propagation. Contributors and agents can run each tier.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Select tests from a Git range plus staged, unstaged and untracked files, defaulting to full coverage for missing push ranges or unmapped changes. 2. Connect the selector to pre-push while retaining the full manual gate and existing scans. 3. Document the tiers, exercise them with disposable Git fixtures and run the gate.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Added staged, unstaged and untracked change selection, including deleted paths and shared test helpers. The new helper test caught a nonportable word boundary in Git grep. After the fix all eight selector tests passed. The smoke tier passed 280 tests on Linux.
<!-- SECTION:NOTES:END -->
