---
id: TASK-153
title: Update encoding audit queries for the current email identifier
status: Done
assignee: []
created_date: '2026-10-23 06:53'
updated_date: '2026-12-22 12:01'
labels: []
dependencies: []
priority: low
type: bug
ordinal: 122000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
scripts/audit_encoding.py selects message_id from emails, but the current archive schema uses email_id. The audit fails before scanning a current archive. Update its query and row naming, with a synthetic current-schema regression.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The encoding audit scans a synthetic archive using the current email_id schema.
- [x] #2 The full pre-push gate passes and the fix is committed.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Add a test that runs the audit on a synthetic archive in the current schema, then select and report email_id.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The cause still held: the query failed with 'no such column: message_id'. The script now selects and prints email_id. The TASK-152 commit repaired a second fault, an import that stopped the script before it reached the query.

tests/test_encoding_audit.py runs the script on synthetic archives in the current schema, with one clean message and one damaged attachment name. Both cases failed before the change. The full pre-push gate passed.
<!-- SECTION:NOTES:END -->
