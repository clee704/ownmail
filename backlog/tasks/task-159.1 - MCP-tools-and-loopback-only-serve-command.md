---
id: TASK-159.1
title: MCP tools and loopback-only serve command
status: To Do
assignee: []
created_date: '2026-12-11 05:46'
labels: []
dependencies: []
parent_task_id: TASK-159
ordinal: 129000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Add the ownmail[mcp] extra and ownmail mcp serve with search_messages, read_message and list_recent, bound to loopback only. See doc-12.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 ownmail[mcp] extra adds mcp; base install unchanged; missing extra prints an install hint
- [ ] #2 search_messages, read_message and list_recent return the same bounded JSON as the CLI JSON commands
- [ ] #3 serve refuses a non-loopback bind
- [ ] #4 Tests drive the tools through an MCP client session and prove no archive, index or sidecar write
<!-- AC:END -->
