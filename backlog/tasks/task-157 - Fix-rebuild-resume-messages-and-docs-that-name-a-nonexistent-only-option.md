---
id: TASK-157
title: Fix rebuild resume messages and docs that name a nonexistent --only option
status: Done
assignee: []
created_date: '2026-11-27 04:26'
updated_date: '2026-12-22 11:58'
labels: []
dependencies: []
priority: low
ordinal: 126000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The rebuild command selects a mode with --index-only, --date-only, --sidecars-only and --threads-only. It has no --only option. The dates backfill's resume message, a commands.py docstring and docs/archive.md tell users to run 'ownmail rebuild --only dates' or '--only sidecars', which argparse rejects. Point every reference at the real flags, or replace the flags with one --only choice if that reads better, and cover the resume message with a test.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Every user-facing rebuild instruction names a flag the CLI accepts
- [x] #2 A test fails if the dates resume message names an unknown option
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Keep the existing flags. Extend the dates interrupt test to run the command its message prints, then correct the message, docstring and docs.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The cause still held. Kept the separate flags, since scripts may use them. The dates resume message now names --date-only, and docs/archive.md and the docstring name --sidecars-only. A search of the package, docs and README finds no other --only reference.

The interrupt test now runs the printed command through the CLI and checks that the remaining dates are filled. It failed before the fix with 'unrecognized arguments: --only dates'.
<!-- SECTION:NOTES:END -->
