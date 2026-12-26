---
id: TASK-216
title: Say when a search leaves out messages without a date
status: To Do
assignee: []
created_date: '2026-12-26 09:17'
labels:
  - search
dependencies: []
priority: medium
ordinal: 187000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Search leaves out archived messages whose date ownmail could not read, and gives no hint that it did. A user who searches for words from such a message concludes that it is not in the archive. Only `ownmail list-unknown` shows these messages. Reproduced with a synthetic message that has no usable Date header.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A search that leaves out matching messages without a date says so on the command line, in the web reader and in JSON output, or includes them
- [ ] #2 The message tells the user how to see them
- [ ] #3 Searches with a date filter still leave them out
<!-- AC:END -->
