---
id: TASK-227
title: Show one result for a message with labels that differ only in case
status: To Do
assignee: []
created_date: '2026-12-27 00:26'
labels:
  - search
dependencies: []
priority: low
ordinal: 197000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
label: ignores case, and the query joins the label table, so `label:Topic` returns a message twice if it has both the labels Topic and TOPIC. Reproduced with a synthetic archive. Found in the review of TASK-216; older than that change for messages with a date.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Such a message appears once in the web interface, the command line, JSON and MCP, with pages of the right size
- [ ] #2 Sidebar counts match the number of results
- [ ] #3 Search time for a common label does not grow noticeably on a large synthetic archive
<!-- AC:END -->
