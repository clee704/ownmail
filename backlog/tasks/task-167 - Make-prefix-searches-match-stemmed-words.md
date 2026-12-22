---
id: TASK-167
title: Make prefix searches match stemmed words
status: Done
assignee: []
created_date: '2026-12-22 11:19'
updated_date: '2026-12-22 17:31'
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
- [x] #1 invitati*, meetin* and universi* find invitation, meeting and university, also in subject:, from:, to: and attachment: filters
- [x] #2 Search time for prefix queries is measured on synthetic mail before and after
- [x] #3 Remove the strict xfail marks naming this task in tests/test_search_recall.py
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Approved by the maintainer on 2026-12-22 as option 2: index an unstemmed copy of each inflected word, ending in a marker the stemmer leaves alone. Implemented in ownmail/search_text.py with TASK-165 and TASK-166.

Why not complete the prefix in the query: the index holds only stems, so a completion is a guess. With the guess that fixes meetin*, within* returned mail with 'with', justin* 'just' and coin* 'co'.

- A copy is stored only for endings that can leave a stem shorter than a prefix. In natural English text that is about a fifth of the distinct words in a message.
- Found on the way: the stemmer reads pay* as pai*, so it missed payment, and key* missed keyboard. Such a prefix, or one that ends in -ing, now also searches with an added e, which the stemmer drops again. pay* still finds pays, and reply* still finds replies.
- Checked against FTS5 itself with 134,492 dictionary words and invented inflections of them: 156,523 of 1,234,720 prefix and word pairs missed before. 3,925 miss after it, nearly all for invented words. In 3.6 MB of natural English text, three words still miss a prefix, all compounds or names.
- A prefix after punctuation, such as team-meetin*, still sees only stems, because it is a phrase and copies stand after the text.

Size and speed are in TASK-165: the English index grew 1.18 times in total, against 1.8 times for the prototype on random text.
<!-- SECTION:NOTES:END -->
