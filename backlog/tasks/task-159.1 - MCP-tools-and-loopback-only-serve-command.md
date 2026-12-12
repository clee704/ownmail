---
id: TASK-159.1
title: MCP tools and loopback-only serve command
status: Done
assignee: []
created_date: '2026-12-11 05:46'
updated_date: '2026-12-11 21:56'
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
- [x] #1 ownmail[mcp] extra adds mcp; base install unchanged; missing extra prints an install hint
- [x] #2 search_messages, read_message and list_recent return the same bounded JSON as the CLI JSON commands
- [x] #3 serve refuses a non-loopback bind
- [x] #4 Tests drive the tools through an MCP client session and prove no archive, index or sidecar write
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
- JSON search/read acquisition moved from cli.py to ownmail/json_reads.py (search_document, read_document). The CLI prints the returned document; the MCP tools return it as one text content block with is_error set on nonzero status, so tool output is byte-identical to the CLI.
- list_recent passes sort=date_desc to the same search_document; the query parser treats an empty query without FTS as newest first already, so the ordering test uses an FTS query where relevance and date order differ.
- Tools are built with the SDK's MCPServer and served with run("streamable-http", stateless_http=True, json_response=True) at /mcp. With a loopback host the SDK enables Host header checks (DNS rebinding protection); a live smoke test answered 421 for a foreign Host.
- Loopback check accepts localhost and any loopback IP literal; everything else is refused with a pointer to TASK-159.3. Default port 8081, next to the web UI's 8080.
- The SDK is imported only in ownmail/mcp_server.py, which cli.py imports inside the mcp branch. A subprocess test asserts importing ownmail.cli loads no mcp modules. The missing-extra test must blank every mcp.* entry in sys.modules, because a cached submodule satisfies an import even when the top-level package is blanked.
- CI and the CONTRIBUTING dev setup now install .[dev,mcp] so the tool tests run.
- Tool parameters are typed ints; non-integer input is rejected by the SDK's argument validation before reaching the shared function, so that case is an SDK tool error rather than the ownmail envelope.

PR #4 review fixes (2026-12-11): serve passes explicit TransportSecuritySettings, because the SDK enables Host/Origin checks only for 127.0.0.1, localhost and ::1; a test drives the served Streamable HTTP app and expects 421 for a foreign Host on every loopback spelling. localhost is accepted only when every resolved address is loopback. serve validates configuration before binding, warns when the archive directory is missing, runs with stdout bound to stderr so threaded tool calls cannot leave sys.stdout misrouted, brackets IPv6 in the URL, and exits 0 on Ctrl-C like ownmail serve. parse_secret_ref no longer echoes the value. list_recent keeps search's Active-first grouping (TASK-108) and now says so; a test with an Active cache and capture sidecars covers it and AC #4's sidecar claim. Deferred: deep-offset Active search cost (new task) and absolute paths in MCP output (TASK-159.3 notes).
<!-- SECTION:NOTES:END -->
