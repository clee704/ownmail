---
id: TASK-206
title: Suggest a spelling when a search finds nothing
status: To Do
assignee: []
created_date: '2026-12-25 23:57'
labels:
  - search
dependencies: []
priority: medium
ordinal: 179000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A misspelled word such as mortage or reciept returns nothing in ownmail, with no hint. Gmail shows "Did you mean: mortgage". Apple Mail finds the messages with the corrected word.

Suggest a word that the archive contains, and let the reader run that search with one click. Leave the results of the typed search unchanged. Found on 2026-12-25 by running the same searches in ownmail, Gmail and Apple Mail on one real archive.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A search with one misspelled word and no results suggests a similar word that occurs in the archive
- [ ] #2 The suggestion runs as a new search only when the reader chooses it
- [ ] #3 A search with results, or with no similar word in the archive, shows no suggestion
- [ ] #4 The suggestion adds no noticeable delay on a large archive, measured and recorded in the notes
<!-- AC:END -->
