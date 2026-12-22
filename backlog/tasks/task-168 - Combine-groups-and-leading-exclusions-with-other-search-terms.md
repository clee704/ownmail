---
id: TASK-168
title: Combine groups and leading exclusions with other search terms
status: To Do
assignee: []
created_date: '2026-12-22 11:19'
labels:
  - search
dependencies: []
priority: medium
type: bug
ordinal: 140000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A parenthesized group next to another term returns nothing: 'dinner (tonight OR movie)', '(dinner) (movie)' and a phone number typed as '(555) 010-9999'. So does a search that starts with an exclusion, such as '-movie dinner'. JSON search reports invalid_query; the web page and plain CLI show no results. In addition, 'dinner -movie popcorn' excludes only mail that has both movie and popcorn.

Cause: FTS5 adds no implicit AND next to parentheses, NOT needs a left operand, and implicit AND binds tighter than NOT. parse_query joins its parts with spaces.

Options:
1. Emit explicit AND between terms and move exclusions after the positive terms of their group. An exclusion with no positive term needs a rowid NOT IN subquery or a clear error.
2. Return a parse error for these queries, so the user knows to rewrite them.

Recommendation: option 1. '-(...)' currently drops its minus sign and must be handled in the same change. TASK-116 documented the current behavior on the help page, so update its examples. No index change. Found by the TASK-161 recall corpus.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A group beside another term, a leading exclusion, and an exclusion followed by a term each return the expected messages
- [ ] #2 The help page examples and their tests describe the new behavior
- [ ] #3 Remove the strict xfail marks naming this task in tests/test_search_recall.py
<!-- AC:END -->
