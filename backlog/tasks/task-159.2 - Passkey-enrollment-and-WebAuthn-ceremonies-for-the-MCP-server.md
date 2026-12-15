---
id: TASK-159.2
title: Passkey enrollment and WebAuthn ceremonies for the MCP server
status: Done
assignee: []
created_date: '2026-12-11 05:46'
updated_date: '2026-12-15 06:32'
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
- [x] #1 Auth state lives in its own SQLite file, never ownmail.db
- [x] #2 Passkeys are added only by host commands through single-use enrollment links
- [x] #3 Sign-in verifies origin, RP ID, user verification and the signature counter
- [x] #4 Unreadable store refuses every private request
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Review from eb44d96. Use a separate SQLite store next to the index and host commands to manage enrollment. Test single-use links, registration, sign-in, counter updates and refusal when the store is unavailable. Keep OAuth and public serving in TASK-159.3.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The maintainer approved webauthn>=3.0.1,<4 in ownmail[mcp], a separate auth database and host-managed passkeys with one-time links shown only to the operator. Starlette was already required by the MCP SDK and is now declared directly for the HTTP routes.

The server reads configuration once so the archive and auth store stay together until restart. A loopback installation without a store still works. Once a store is present, losing it or either table returns 503. The passkey page verifies a credential without issuing a grant. OAuth and public access remain in TASK-159.3.

Verified with synthetic ES256 keys, Chromium’s virtual authenticator, and the full pre-push suite (5,289 tests, 96.62% coverage). Regression tests failed with user verification, link consumption, store checks or db_dir selection disabled. Review fixes cover configuration changes, store loss before the first request, missing tables and invalid db_dir. Maintainer review and merge remain pending.

Review of the tip merged with master (Codex and Claude): enroll now finishes a store file left without tables (by a failed first enroll or a SQLite shell) and sets it to 0600, and reset without --yes exits 1. Ceremony eviction by unauthenticated sign-in requests moved to TASK-159.3 because only the owner's private proxy reaches /passkey until public serving. Dismissed: no store after a restart runs loopback mode by design, deep index corruption still fails closed on passkey routes, and the remaining cases need the owner's enrollment link and harm nothing. A third pass found nothing to change: a symlink swapped in before the chmod needs write access to the store directory, which already allows planting a store, and an empty store left in WAL mode or read-only only exposes non-secret rows briefly or fails one enroll before a retry succeeds.
<!-- SECTION:NOTES:END -->
