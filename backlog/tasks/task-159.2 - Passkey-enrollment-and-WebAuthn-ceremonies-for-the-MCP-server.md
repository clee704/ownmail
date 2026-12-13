---
id: TASK-159.2
title: Passkey enrollment and WebAuthn ceremonies for the MCP server
status: In Progress
assignee: []
created_date: '2026-12-11 05:46'
updated_date: '2026-12-13 17:35'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Review from eb44d96. Use a separate SQLite store next to the index and host commands to manage enrollment. Test single-use links, registration, sign-in, counter updates and refusal when the store is unavailable. Keep OAuth and public serving in TASK-159.3.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The maintainer approved webauthn>=3.0.1,<4 in ownmail[mcp], a separate auth database and host-managed passkeys with one-time links shown only to the operator. Submit the changes for review in a PR.
<!-- SECTION:NOTES:END -->
