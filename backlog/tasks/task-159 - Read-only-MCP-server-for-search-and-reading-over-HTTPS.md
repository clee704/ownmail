---
id: TASK-159
title: Read-only MCP server for search and reading over HTTPS
status: In Progress
assignee: []
created_date: '2026-12-11 05:40'
updated_date: '2026-12-15 05:49'
labels:
  - feature
dependencies: []
priority: medium
ordinal: 128000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Let MCP clients search and read the archive, including Claude as a custom connector. Expose read-only MCP tools over Streamable HTTP: search messages, read a message, read a thread, list recent mail. Reuse the bounded JSON search and read paths from TASK-111 and TASK-112 and the read-only index view. Claude reaches custom connectors from Anthropic's cloud, so the endpoint must be publicly reachable over HTTPS or go through an MCP tunnel.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Tools search_messages, read_message, read_thread and list_recent return bounded JSON from read-only indexes
- [x] #2 No tool writes the archive, index or sidecars
- [ ] #3 Every request without valid credentials is rejected
- [ ] #4 Documented setup for HTTPS exposure and adding the custom connector
- [ ] #5 Tests cover each tool, auth rejection and protocol errors
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The maintainer chose OAuth with passkey consent before public exposure. The MCP SDK stays in the optional ownmail[mcp] extra. See [doc-12](<../docs/doc-12 - MCP-server-with-passkey-backed-OAuth.md>) for the design and alternatives.

[PR #4](https://github.com/clee704/ownmail/pull/4) merged the loopback server and three read-only tools (TASK-159.1, d112ff8). [PR #3](https://github.com/clee704/ownmail/pull/3) merged thread grouping (TASK-6.1, eb44d96). TASK-159.4 added read_thread on master, completing the tool set; AC #1 and #2 are verified by the tool tests, which compare substantive files before and after each call.

TASK-159.2 covers passkeys. TASK-159.3 depends on it for OAuth and public serving.

TASK-159.2 is implemented on feat/mcp-passkeys. Start TASK-159.3 from master after the passkey PR merges. The existing loopback endpoint grants no remote access.

PR #5 predates read_thread and conflicts with master. Merging it means carrying its get_config parameter into json_reads' _read_selected and thread_document and into the auto-merged read_thread tool's call.
<!-- SECTION:NOTES:END -->
