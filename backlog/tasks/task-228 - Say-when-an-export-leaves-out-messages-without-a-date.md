---
id: TASK-228
title: Say when an export leaves out messages without a date
status: Done
assignee: []
created_date: '2026-12-27 00:26'
updated_date: '2026-12-27 14:56'
labels:
  - export
dependencies: []
priority: low
ordinal: 198000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Since TASK-216, search includes messages whose date ownmail could not read, but mbox and PDF export still leave them out. The README says so; the command and the web interface do not. The count that a search shows can therefore be larger than the exported file.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 An export includes the undated messages, or says how many it left out
- [x] #2 Tests cover mbox and PDF export of a search with an undated message
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Return the number of undated matches from the mbox and PDF exports, print it in the export command, and say so in the README. The selection does not change.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Both export formats now return how many matches they left out, and the export command prints "Left out N message(s) without a date". The selection and the exit status do not change. The web interface has no archive export, so it has no count to show and did not change.

Checks: one new test per format exports a search with undated matches. Both fail when the command does not print the count. The smoke tests and the pre-push gate for the whole change pass.
<!-- SECTION:NOTES:END -->
