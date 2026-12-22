---
id: TASK-179
title: Accept messages whose Message-ID or Date holds raw 8-bit bytes
status: To Do
assignee: []
created_date: '2026-12-22 13:33'
labels:
  - parser
dependencies: []
priority: low
ordinal: 152000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Importing a message fails when its Message-ID or Date header holds a raw non-ASCII byte. Found while working on TASK-175 with synthetic messages; the behavior is older.

Cause: email.message_from_bytes without a policy returns a Header object for such a value. _local_provider_id calls strip() on it and import_email raises AttributeError; _parse_email_datetime passes it to a regular expression and the import reports an error. Downloads also use _parse_email_datetime, and the IMAP provider calls strip() on Message-ID; neither was tested.

Recommendation: convert the values to str in those functions, and check that the provider ID of other messages stays the same.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Synthetic messages with such a Message-ID or Date are imported and indexed
- [ ] #2 The download paths that read these headers are tested with the same messages
<!-- AC:END -->
