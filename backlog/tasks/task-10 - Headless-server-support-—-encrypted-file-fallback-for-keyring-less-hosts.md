---
id: TASK-10
title: Headless server support — encrypted file fallback for keyring-less hosts
status: To Do
assignee: []
created_date: '2026-07-24 20:29'
updated_date: '2026-12-22 17:34'
labels: []
milestone: m-4
dependencies: []
priority: low
ordinal: 33000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Carried over from ROADMAP.md's unscheduled Backlog section: 'Encrypted file fallback for servers without a desktop keyring.'

keychain.py currently requires a working keyring backend (macOS Keychain, Windows Credential Locker, or a Linux Secret Service provider). On a headless Linux box - the natural place to run ownmail on a schedule - there's usually no D-Bus session and no Secret Service, so setup and every subsequent run fail with no usable fallback. Add an encrypted-file credential store used only when no keyring backend is available. It must cover every stored secret: client credentials, the Gmail token, IMAP passwords, and the separate cleanup OAuth token (TASK-14.2). config.parse_secret_ref accepts only keychain: references today and is the natural extension point. The passphrase is supplied by env var or prompt.

Touches credential handling, which is a STOP-and-ask area per AGENTS.md: get the design signed off (key derivation, file location/permissions, how the passphrase reaches a cron job without ending up in a process listing) before implementing.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Credentials can be stored and loaded on a host with no keyring backend available
- [ ] #2 Keyring remains the default when one is available; the file fallback is opt-in or auto-detected, never silently preferred
- [ ] #3 Credential file is encrypted at rest with restrictive permissions, and the passphrase never lands in argv or logs
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Design proposed in doc-13 on 2026-12-22. The maintainer confirmed that ownmail should support servers without a keychain. The design still needs approval before implementation.
<!-- SECTION:NOTES:END -->
