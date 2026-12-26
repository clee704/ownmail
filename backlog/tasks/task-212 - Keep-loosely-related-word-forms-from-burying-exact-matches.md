---
id: TASK-212
title: Keep loosely related word forms from burying exact matches
status: To Do
assignee: []
created_date: '2026-12-25 23:57'
updated_date: '2026-12-26 07:11'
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

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Found on 2026-12-25, before the decision: quotes do not turn off stemming, although the help page calls them an exact phrase. A quoted "reservation" also finds reserved, and "hotel reservation" also finds hotel reserved. Gmail documents both + and quotes as exact, and Google web search documents only quotes.

The maintainer expected quotes to mean an exact match. That gives a fourth option, now recommended over option 1: a quoted word or phrase matches only the words as typed, and + is not added. Unquoted searches stay as they are.

The copies from TASK-167 are not enough. The index holds one for reservation and meeting but none for reserved, meet or hotel, so it cannot tell meet from meeting. Exact quotes need an index change, which can share the rebuild of TASK-207 and TASK-210. The copies also stand after the text, so an exact phrase needs a check of its own.
<!-- SECTION:NOTES:END -->
