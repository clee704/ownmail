---
id: TASK-159.4
title: read_thread MCP tool
status: To Do
assignee: []
created_date: '2026-12-11 05:46'
updated_date: '2026-12-13 17:33'
labels: []
dependencies:
  - TASK-159.1
  - TASK-6.1
parent_task_id: TASK-159
ordinal: 132000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Add read_thread using the thread membership from TASK-6.1. See doc-12.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 read_thread returns every locally available message in the thread, bounded, oldest first
- [ ] #2 Unknown IDs and single-message threads return distinct, correct results
<!-- AC:END -->
