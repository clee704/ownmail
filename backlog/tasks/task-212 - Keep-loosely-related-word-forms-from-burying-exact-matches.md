---
id: TASK-212
title: Keep loosely related word forms from burying exact matches
status: In Progress
assignee: []
created_date: '2026-12-25 23:57'
updated_date: '2026-12-26 08:18'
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
- [x] #1 The maintainer has chosen an option, and the choice is recorded here
- [x] #2 A search for "reservation" in quotes does not return a message whose only related word is reserved, and an unquoted search finds what it found before
- [x] #3 The recall tests from TASK-161 still pass, or each changed expectation is approved
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Found on 2026-12-25, before the decision: quotes do not turn off stemming, although the help page calls them an exact phrase. A quoted "reservation" also finds reserved, and "hotel reservation" also finds hotel reserved. Gmail documents both + and quotes as exact, and Google web search documents only quotes.

The maintainer expected quotes to mean an exact match. That gives a fourth option, now recommended over option 1: a quoted word or phrase matches only the words as typed, and + is not added. Unquoted searches stay as they are.

The copies from TASK-167 are not enough. The index holds one for reservation and meeting but none for reserved, meet or hotel, so it cannot tell meet from meeting. Exact quotes need an index change, which can share the rebuild of TASK-207 and TASK-210. The copies also stand after the text, so an exact phrase needs a check of its own.
Decided on 2026-12-26: the fourth option. A quoted word or phrase matches only the words as typed, + is not added, and unquoted searches stay as they are.

It changes the search index, so it lands through a pull request. It starts after TASK-206, whose spelling suggestion reads the same index and also handles quoted words.

Design (2026-12-26): each index column holds the text followed by a marked copy of all its words, in order. The stemmer leaves marked words alone, so a quoted word or phrase is an ordinary FTS5 phrase of marked words. The copies replace the partial ones from TASK-167 and also serve prefix searches. INDEX_FORMAT is 3; the schema is unchanged.

Compared with one marked copy of each distinct word per message, plus a check of the message files for phrases. On 6,000 synthetic messages (15.8 MB of text, Zipf word frequencies): the index was 14.0 MB before, 21.6 MB with all words in order and 21.2 MB with distinct words. The second design saves 2% and needs about 4.5 ms per candidate message, so it was rejected. Indexing CPU time did not grow (2.7 s before, 2.4 s after). Exact searches took 0.05 to 3.2 ms and unquoted ones 0.6 to 2.3 ms. index_text takes 0.28 s for 4 million characters and stays linear.

Unquoted searches returned the same messages in all 13 queries compared. The first 20 by relevance overlapped by 85 to 100% for words and by 65 to 70% for prefixes, whose copies now count every occurrence.

An index in an older format keeps matching other word forms in quotes until 'ownmail rebuild', and the existing notice appears. The archive and the Active cache are each searched in their own format. The Active cache rebuilds its index when it is opened.

In a quoted to:, subject: or attachment: value that ends in *, the words before the last match only as typed and the last one is a prefix, so subject:"hotel meetin*" finds "hotel meeting" but not "hotels meeting". The star has no meaning in other quoted text, and a complete address in to: is looked up as an address.

The marked copy matches a phrase only where FTS5 splits it like the text. Format characters, such as those that isolate a text direction, are therefore indexed as spaces, and marks at which FTS5 would split a Cyrillic word, such as an underline or a strikethrough, are dropped. A test compares the words of text and copy with fts5vocab.

Caveats: the prefix before a * is still stemmed, as without quotes, so "hotel meeting*" in a filter also finds "hotel meets". A few letters and signs newer than Unicode 6.1, and vowel points in Arabic and Hebrew, are not covered. Spelling suggestions in quotes try words as typed first, then stems, and offer a stem's word only if the quoted search finds it.
<!-- SECTION:NOTES:END -->
