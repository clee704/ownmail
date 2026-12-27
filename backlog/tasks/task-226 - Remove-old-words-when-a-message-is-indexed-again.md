---
id: TASK-226
title: Remove old words when a message is indexed again
status: To Do
assignee: []
created_date: '2026-12-27 00:26'
labels:
  - search
dependencies: []
priority: medium
ordinal: 196000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
When ownmail indexes a message that is already in the search index, it adds the new text and keeps the old words, because the index does not store the text it would need to remove them. Reproduced with ArchiveDatabase: after indexing one message with a second body, a search for a word of the first body still finds it. Only a rebuild that recreates the index clears the old words. A plain rebuild after an index format change does that; `ownmail rebuild --force --pattern` and a run that indexes only changed messages do not. The solution may change the index table, which needs the maintainer's approval.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 After a message is indexed again, words that its text no longer has do not find it, or the documentation says which rebuild clears them
- [ ] #2 A test indexes one message twice with different text and checks both searches
<!-- AC:END -->
