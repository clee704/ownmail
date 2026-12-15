---
id: TASK-159.4
title: read_thread MCP tool
status: Done
assignee: []
created_date: '2026-12-11 05:46'
updated_date: '2026-12-15 05:48'
labels: []
dependencies:
  - TASK-159.1
  - TASK-6.1
parent_task_id: TASK-159
ordinal: 132000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Add read_thread using the thread membership from TASK-6.1 once PR #3 merges. See doc-12.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 read_thread returns every locally available message in the thread, bounded, oldest first
- [x] #2 Unknown IDs and single-message threads return distinct, correct results
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Review from eb44d96. Add read_thread to the MCP server over the existing read-only view: stored thread membership, oldest first by indexed date, pages with limit/offset, per-message body_limit, entries shaped like read_message. A cached Active copy of an archived message reads as the archived copy, as in search; ownmail Trash members are left out except the selected message. An unreadable member gets a per-message error instead of failing the page. Share read_document's acquisition and error mapping. No CLI command, schema change or dependency; commits go to master.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
read_thread pages the thread stored in the archive index (thread_members), so it reflects the last grouping refresh. Entries share read_message's fields through one decoder. Order is the indexed email_date, undated messages last, ties by ID. A cached Active copy with a verified owned copy reads as the archived copy, using the archive_id that active_infos already computes, as search does. Members in ownmail's Trash are left out unless selected. A member that cannot be read or parsed gets a per-entry parse_failed or unavailable error, so one bad file does not hide the thread.

Bounds reuse search pagination (limit 1-500, default 20) and read's body_limit (1-100000, default 5000, about one maximum read_message body per default page). read_document and thread_document share validation, acquisition and error mapping; search and thread pages share the pagination object. No CLI command was added.

doc-12's subtask table planned a separate PR, but its decision text routes only subtasks that add a dependency, auth state or a public listener through PRs, so this landed on master.

Verified with tests that failed when date order, cached-copy merging, the Trash rule, undated ordering, per-entry errors or the offset in has_more were removed, and with the full pre-push gate.
<!-- SECTION:NOTES:END -->
