---
id: TASK-171
title: Honor db_dir in the encoding audit script
status: Done
assignee: []
created_date: '2026-12-22 12:01'
updated_date: '2026-12-22 12:10'
labels: []
dependencies: []
priority: low
type: bug
ordinal: 144000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
scripts/audit_encoding.py builds EmailArchive from archive_root alone and drops the rest of the configuration. With db_dir set, it creates an empty ownmail.db in the archive root and reports that it checked 0 emails. Pass the loaded configuration. Found while working on TASK-153.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 With db_dir configured, the audit reads the configured database and creates none in the archive root
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Add a test that audits an archive with db_dir configured, then pass the loaded configuration to EmailArchive.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The cause still held: the new test, run before the fix, reported 0 emails checked. EmailArchive now receives the loaded configuration, or an empty one when no config file exists. The test audits a synthetic archive with db_dir set and confirms that no database appears in the archive root.
<!-- SECTION:NOTES:END -->
