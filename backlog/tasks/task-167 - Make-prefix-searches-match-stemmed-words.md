---
id: TASK-167
title: Make prefix searches match stemmed words
status: To Do
assignee: []
created_date: '2026-12-22 11:19'
updated_date: '2026-12-22 11:19'
labels:
  - search
dependencies:
  - TASK-168
priority: medium
type: bug
ordinal: 141000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A prefix that ends inside a removable suffix finds nothing. 'invit*' finds invitation, but 'invitati*', 'meetin*' for meeting and 'universi*' for university miss. Typing more of the word loses the match.

Cause: the porter tokenizer indexes stems ('invit', 'meet', 'univers'), and those are shorter than the typed prefix.

Options:
1. In parse_query, OR the prefix with its completions by the Porter suffixes it could be part of, such as invitati* OR invitation. FTS5 stems the completions. No index change. It needs explicit AND next to the added parentheses, because FTS5 adds none there.
2. Index unstemmed text beside the stems, which grows the index and needs a schema change.

Recommendation: option 1, after TASK-168, which settles the explicit AND. Found by the TASK-161 recall corpus.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 invitati*, meetin* and universi* find invitation, meeting and university, also in subject:, from:, to: and attachment: filters
- [ ] #2 Search time for prefix queries is measured on synthetic mail before and after
- [ ] #3 Remove the strict xfail marks naming this task in tests/test_search_recall.py
<!-- AC:END -->
