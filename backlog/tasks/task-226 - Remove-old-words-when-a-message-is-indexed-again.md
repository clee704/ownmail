---
id: TASK-226
title: Remove old words when a message is indexed again
status: Done
assignee: []
created_date: '2026-12-27 00:26'
updated_date: '2027-01-01 06:51'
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
- [x] #1 After a message is indexed again, words that its text no longer has do not find it, or the documentation says which rebuild clears them
- [x] #2 A test indexes one message twice with different text and checks both searches
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Review base: c65e734.

The search index cannot delete a row without the text that was indexed, and ownmail does not store that text. So a message that the index already has now moves to a row number that was never used, together with its labels and recipients. Search joins the index to messages by row number, so the old words find nothing. No table or index definition changes.

- Other process: a rebuild of label files, relabel and update-labels can run while another process indexes mail again. They now find labels by message ID inside the write transaction. By row number, a label file could have been written empty.
- verify --fix: 'the newest stays' now goes by download time, because the highest row number can belong to mail that was indexed again.
- The space of the old text in the index stays in use until 'ownmail rebuild --force' without --pattern. docs/archive.md says so.
- Mail that already had old words in an existing index loses them when it is indexed again or at a full rebuild.
- Not chosen: the FTS5 option contentless_delete=1. It needs SQLite 3.43 and a new index table.

Each new test was checked against code with that part of the fix removed.
<!-- SECTION:NOTES:END -->
