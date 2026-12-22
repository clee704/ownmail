---
id: TASK-167
title: Make prefix searches match stemmed words
status: To Do
assignee: []
created_date: '2026-12-22 11:19'
updated_date: '2026-12-22 11:51'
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

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Stopped on 2026-12-22 for the owner's decision. The stated cause is right, but option 1 makes working prefix searches return unrelated mail, so no code changed.

The index holds only stems. A message with 'meeting' and a message with only 'meet' look the same, so a query cannot check that a word starts with the typed prefix. A completion is a guess, and the guess that fixes meetin* (add g) breaks other prefixes. Tried with a prototype on the same tokenizer:

| Search | Would also return mail with |
| --- | --- |
| within* | with |
| justin* | just |
| coin* | co |
| offi* | of |
| parti* | part |
| appli* | apple |
| imagi* | image |

Requiring two typed letters of -ing removes offi*, parti* and appli*. It leaves within*, justin* and coin*, which have the same shape as meetin*. Of 2,386 dictionary words in -in, 336 complete to the stem of an unrelated dictionary entry.

Options:
1. Add completions only when the prefix matches nothing in the index. Needs no index change. justin* still returns 'just' in an archive without a Justin, and results depend on which other words the archive holds.
2. Index an unstemmed copy of each inflected word, ending in a marker letter that the stemmer leaves alone, after the stemmed text of the same column. No schema, tokenizer or query change: meetin* then matches the copy of 'meeting'. It changes index contents and needs a full rebuild.
3. Leave it. A shorter prefix, such as meet*, finds the word today.

Recommendation: option 2, decided together with TASK-165 and TASK-166, which change index contents too, so one rebuild covers all three.

Prototype of option 2 on 5,000 synthetic messages: meetin*, invitati* and universi* found exactly the messages with such a word, and the whole-word searches tried returned the same messages. The index was 1.8 times as large; random text has more distinct words than real mail, so expect less. A prefix lookup took 0.01 to 0.02 ms, against 0.01 ms now. Completions took up to 0.03 ms. Check result ranking when implementing it, because the copies make each text longer.
<!-- SECTION:NOTES:END -->
