---
id: TASK-212
title: Keep loosely related word forms from burying exact matches
status: To Do
assignee: []
created_date: '2026-12-25 23:57'
labels:
  - search
dependencies: []
priority: medium
ordinal: 185000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The stemmer reduces reservation and reserved to the same form, so a search for reservation returns every message with "All rights reserved" in its footer. meeting also finds meet, and cancellation finds cancel. Results are sorted by date by default, so the wanted messages are lost among the others. Gmail returns only close forms such as plurals. Found on 2026-12-25 by running the same searches in ownmail, Gmail and Apple Mail on one real archive.

It needs the maintainer's decision:

1. Accept +word for exactly that word, as Gmail does, and explain it in the search help. Recommended: normal searches still find everything they find now.
2. Match only close forms by default, with a gentler stemmer. Closest to Gmail, but needs a rebuild and gives up some matches that work today.
3. Keep the current behavior.

Check whether the unstemmed copies from TASK-167 are enough for option 1 or whether it also needs an index change.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The maintainer has chosen an option, and the choice is recorded here
- [ ] #2 With option 1 or 2, there is a search for reservation that does not return a message whose only related word is reserved
- [ ] #3 The recall tests from TASK-161 still pass, or each changed expectation is approved
<!-- AC:END -->
