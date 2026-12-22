---
id: TASK-165
title: 'Find words inside Chinese, Japanese, Korean and Thai text'
status: Done
assignee: []
created_date: '2026-12-22 11:19'
updated_date: '2026-12-22 17:31'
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
- [x] #1 A word inside an unspaced Chinese, Japanese or Thai sentence, and a Korean noun followed by a particle, are each found in subjects, bodies and attachment names
- [x] #2 Search time and index size are measured on synthetic mail before and after
- [x] #3 Remove the strict xfail marks naming this task in tests/test_search_recall.py
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Approved by the maintainer on 2026-12-22. Implemented together with TASK-165, TASK-166 and TASK-167 in ownmail/search_text.py, which prepares both the indexed text and the search values, so the two always meet in one form. No schema or tokenizer change.

- Each character of Han, kana, Hangul, Thai, Lao, Burmese and Khmer text becomes a word, and a search value becomes a phrase of them. Lao, Burmese and Khmer have the same problem and need only their ranges.
- A match can cross a word boundary, because no dictionary splits the text.
- An index from an older version no longer matches such searches. sync_state now records the form of the index text under the key search_index. search, serve and verify report an older index, and a plain rebuild then indexes all mail again. That row is data in an existing table.

Measured on synthetic mail, master then this change, one machine under other load. Hits for whole English words are the same, and 17 to 19 of the top 20 results stay when sorted by relevance.

| | 6,000 English messages, 7.3 MB | 2,000 Chinese messages, 2.2 MB |
|---|---|---|
| Index size | 3.6 / 4.2 MB | 2.3 / 2.5 MB |
| Time to index, without parsing | 0.4 / 1.6 s | 0.2 / 0.8 s |
| Common word | 1.8 / 0.8 ms | 0.2 / 3.2 ms, 6 / 1,994 hits |
| Prefix | 2.1 / 1.1 ms (config*) | 2.1 / 4.4 ms |
| Shortest prefix (a*) | 23 / 32 ms | |
<!-- SECTION:NOTES:END -->
