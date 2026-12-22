---
id: TASK-168
title: Combine groups and leading exclusions with other search terms
status: Done
assignee: []
created_date: '2026-12-22 11:19'
updated_date: '2026-12-22 11:48'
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
- [x] #1 A group beside another term, a leading exclusion, and an exclusion followed by a term each return the expected messages
- [x] #2 The help page examples and their tests describe the new behavior
- [x] #3 Remove the strict xfail marks naming this task in tests/test_search_recall.py
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add result-set tests through ArchiveDatabase.search for groups, exclusions, OR precedence and combined filters.
2. Build each AND and OR group explicitly: positive terms first, explicit AND only beside groups, exclusions last. Implicit AND stays between plain terms because FTS5 only skips punctuation there.
3. An expression that only excludes becomes one rowid NOT IN subquery.
4. Compare old and new results on random queries, time both, and update the help page.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Option 1. parse_query now builds each AND group and OR list explicitly: positive terms, then groups joined with an explicit AND, then exclusions. A search or alternative that only excludes becomes the complement of one FTS5 query, applied as a rowid NOT IN subquery. It has no relevance score, so it sorts by date.

Behavior worth knowing:
- Every exclusion covers only its own term or group. 'dinner -movie popcorn' now requires popcorn.
- '-(...)' excludes the group. '-(movie)' used to search for movie.
- An exclusion can be an OR alternative, as in 'apple OR -fig'.
- Implicit AND stays between plain terms, because FTS5 skips a term such as '&' only there.
- NOT in capitals already worked as an exclusion and still does. NEAR before parentheses worked as an FTS5 operator by accident; its group now matches as plain terms, so the same messages and possibly more are found.
- Empty parentheses are ignored beside other terms and are an error alone. An OR with an empty side is an error inside a group too.
- Filters such as label: still cannot go inside parentheses or beside OR.

Tests: seven parse_query tests asserted the FTS5 text 'NOT spam' for a search holding only an exclusion, which FTS5 rejects. They now use a search with a positive term. The export and JSON tests that used '-subject:...' as an invalid search now use an expression too large for FTS5.

Checked with 17,310 random nested queries against an independent evaluator over 255 rows: no wrong result set. The previous parser was right for 3,377 of them. Old and new differ on a query FTS5 accepted before only for the exclusion changes above and for punctuation beside an exclusion.

Best of 15 searches on 5,000 synthetic messages, new/old: one word 0.98, two words 1.00, OR 1.01, exclusion after a term 1.00, prefix 0.99, label only 1.01. Queries that failed before now take 0.4 to 1.9 ms.
<!-- SECTION:NOTES:END -->
