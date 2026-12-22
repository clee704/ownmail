---
id: TASK-171
title: Honor db_dir in the encoding audit script
status: To Do
assignee: []
created_date: '2026-12-22 12:01'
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
- [ ] #1 With db_dir configured, the audit reads the configured database and creates none in the archive root
<!-- AC:END -->
