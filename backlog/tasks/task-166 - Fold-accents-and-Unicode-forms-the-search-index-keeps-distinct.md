---
id: TASK-166
title: Fold accents and Unicode forms the search index keeps distinct
status: In Progress
assignee: []
created_date: '2026-12-22 11:19'
updated_date: '2026-12-22 17:22'
labels:
  - search
dependencies: []
priority: medium
type: bug
ordinal: 139000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Folding covers e with an acute accent, but these pairs do not match: Vietnamese letters with two marks (tieng and tiếng), Greek accents, l and ł, o and ø, ss and ß, fullwidth and halfwidth forms, and composed against decomposed Korean, Japanese and Vietnamese. File names with decomposed Hangul or kana are a common case, because some systems store names that way.

Cause: tokenize='porter unicode61' uses remove_diacritics=1, which skips letters with more than one mark and scripts other than Latin, and FTS5 does not normalize text.

Options:
1. Normalize in Python before indexing and in queries: NFKC, case folding, mark removal and a short table for letters without a decomposition such as ł and ø. No tokenizer change. Marks that distinguish letters, such as Japanese voicing marks and Indic vowel signs, must stay.
2. Set remove_diacritics=2, which fixes only the Vietnamese case and changes the tokenizer.

Recommendation: option 1, together with TASK-165 because both change index contents and need owner approval and a full index rebuild. Found by the TASK-161 recall corpus.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each pair listed above matches in both directions
- [ ] #2 Stored subjects, senders and snippets keep their original spelling
- [ ] #3 Remove the strict xfail marks naming this task in tests/test_search_recall.py
<!-- AC:END -->
