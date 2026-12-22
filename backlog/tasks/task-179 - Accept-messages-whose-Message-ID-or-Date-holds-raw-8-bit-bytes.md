---
id: TASK-179
title: Accept messages whose Message-ID or Date holds raw 8-bit bytes
status: Done
assignee: []
created_date: '2026-12-22 13:33'
updated_date: '2026-12-22 13:54'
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
- [x] #1 Synthetic messages with such a Message-ID or Date are imported and indexed
- [x] #2 The download paths that read these headers are tested with the same messages
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Compare identity, date and file name for a varied synthetic set, before any change.
2. Add failing tests for import, scan, the Gmail and IMAP downloads, Active mail capture and rebuild.
3. Read these headers as text, and give a Message-ID that cannot be decoded an identity that cannot match another message.
4. Repeat the comparison with the new code.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
A raw 8-bit Date stopped the storage of a message in every path: import, scan, Gmail and IMAP downloads, and Active mail capture. A raw Message-ID stopped import and scan. Both are now stored and indexed.

Import and scan identify a message with a raw Message-ID by its content hash, as they do when the header is missing. Converting the value to text, as the task recommended, turns every raw byte into U+FFFD, so two different messages could get one identity and the second would be skipped as a duplicate.

The IMAP provider is unchanged. It already treated such a Message-ID as missing, so each folder copy is downloaded and none are merged. A test now fails if they are merged. On Gmail over IMAP, such a message gets only the label of the folder it is downloaded from, as before.

A raw byte in From raises an error in Python versions without strict address parsing. That now gives the account "unknown", as newer versions already did.

The old and new code were compared on 565 synthetic combinations of normal, folded, encoded, missing, duplicate and malformed Message-ID, Date and From headers. All 363 messages that imported before kept the same provider ID, email ID, file name, content hash, account and date, and the saved download file names and IMAP Message-ID values were unchanged. The other 202 failed before and are now imported.

tests/test_raw_header_bytes.py covers import, scan, rebuild, Gmail, IMAP and Active mail capture. Undoing any part of the fix, or merging raw IMAP IDs, fails a test.
<!-- SECTION:NOTES:END -->
