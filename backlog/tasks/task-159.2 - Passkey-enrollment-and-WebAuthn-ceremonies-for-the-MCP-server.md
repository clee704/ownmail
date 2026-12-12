---
id: TASK-159.2
title: Passkey enrollment and WebAuthn ceremonies for the MCP server
status: To Do
assignee: []
created_date: '2026-12-11 05:46'
labels: []
dependencies:
  - TASK-159.1
parent_task_id: TASK-159
ordinal: 130000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Auth store file, ownmail mcp passkey enroll/list/remove/reset, and WebAuthn registration and sign-in, following doc-12 and beanmanager's sign-in design.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Auth state lives in its own SQLite file, never ownmail.db
- [ ] #2 Passkeys are added only by host commands through single-use enrollment links
- [ ] #3 Sign-in verifies origin, RP ID, user verification and the signature counter
- [ ] #4 Unreadable store refuses every private request
<!-- AC:END -->
