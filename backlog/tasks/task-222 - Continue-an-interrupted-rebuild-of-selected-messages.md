---
id: TASK-222
title: Continue an interrupted rebuild of selected messages
status: Done
assignee: []
created_date: '2026-12-26 09:17'
updated_date: '2026-12-27 00:05'
labels:
  - search
dependencies: []
priority: low
ordinal: 193000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the TASK-207 review by reading the code. When `ownmail rebuild --force --pattern` stops early, a later plain `ownmail rebuild` does not continue it, so some selected messages keep their old index entries and nothing says so.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 After an interrupted rebuild with --pattern, the command says how to finish it or a later run continues it
- [x] #2 A test interrupts the rebuild and checks the remaining messages
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
A forced rebuild with --pattern now marks the selected messages as not indexed before it starts, as a full forced rebuild does. A later plain rebuild then finds the ones that are left, even if the first run was killed. No schema change.

verify and the statistics count these messages as not indexed until a rebuild reaches them. Search does not read the mark, so the old entries stay searchable meanwhile.

A paused --date-only --force run told the user to run --date-only to resume, which did nothing. It now says that a forced run starts over, as --threads-only already did. --file handles one message and prints no such advice.

Limit, unchanged: the full-text table cannot delete a row without its original text, so indexing a message again adds words and keeps the old ones. Only a full forced rebuild removes them.
<!-- SECTION:NOTES:END -->
