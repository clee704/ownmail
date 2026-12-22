---
id: TASK-165
title: 'Find words inside Chinese, Japanese, Korean and Thai text'
status: In Progress
assignee: []
created_date: '2026-12-22 11:19'
updated_date: '2026-12-22 17:22'
labels:
  - search
dependencies: []
priority: high
type: bug
ordinal: 138000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The FTS5 unicode61 tokenizer splits on spaces and punctuation, so an unspaced run of Chinese, Japanese or Thai is one token. A search for a word finds it only when it is the whole run, or when it starts the run and the query ends in '*'. A Korean noun misses when a particle follows it, for example 회의록 in 회의록을.

Options:
1. Put spaces between characters of these scripts in the text passed to FTS5, and do the same in queries, which become phrases. Exact substring matches, no tokenizer or schema change, larger index. An in-memory FTS5 check found a Japanese, a Korean and a Thai word this way.
2. Add a second FTS5 table with the trigram tokenizer. It changes the schema and cannot match the common two-character words.
3. Add a word-segmentation library, which is a new dependency and can split a query differently from a message.

Recommendation: option 1. It changes the index contents, so it needs owner approval and a full index rebuild. Found by the TASK-161 recall corpus.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A word inside an unspaced Chinese, Japanese or Thai sentence, and a Korean noun followed by a particle, are each found in subjects, bodies and attachment names
- [ ] #2 Search time and index size are measured on synthetic mail before and after
- [ ] #3 Remove the strict xfail marks naming this task in tests/test_search_recall.py
<!-- AC:END -->
