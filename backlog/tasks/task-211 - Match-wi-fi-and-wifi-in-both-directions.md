---
id: TASK-211
title: Match wi-fi and wifi in both directions
status: In Progress
assignee: []
created_date: '2026-12-25 23:57'
labels:
  - search
dependencies: []
priority: low
ordinal: 184000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
wi-fi and wifi find different messages in ownmail. Apple Mail returns the same number of messages for both, and Gmail finds wifi when the search is wi-fi. The same applies to words such as e-mail and email. Found on 2026-12-25 by running the same searches in ownmail, Gmail and Apple Mail on one real archive.

Decide first whether a hyphenated search should also try the joined word, which needs no index change, or whether the index should hold both forms, which also finds wi-fi from wifi but needs a rebuild.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 wi-fi finds messages that contain only wifi
- [x] #2 The notes record whether wifi finds messages that contain only wi-fi, and why
- [x] #3 Number ranges, dates, phone numbers and order numbers with hyphens find the same messages as before
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decided on 2026-12-26: the index holds both forms. A word of two letter-only parts with one hyphen is also indexed without the hyphen, and an unquoted search for such a word also tries the joined word. wifi therefore finds messages that contain only wi-fi, and wi-fi finds messages that contain only wifi.

A query-only change finds only one direction: wifi would still miss wi-fi. Holding both forms costs little, and the index already needs the rebuild of TASK-212. INDEX_FORMAT is 4, so an index built by TASK-212 alone (format 3) shows the rebuild notice. Format 3 already holds the marked copies, so quotes stay exact on it and only the joined words are missing. If both tasks are deployed together, one rebuild covers them.

Measured on 6,000 synthetic messages (17.0 MB of text with links, tokens, dates and codes):

- Index size: 25.1 MB before, 25.3 MB after (+0.9%). The query-only change adds nothing.
- Indexing CPU time: 1.9 s before, 2.7 s after, about 0.13 ms more per message.
- Messages found, as before / query only / both forms: wi-fi 525 / 643 / 643, wifi 126 / 126 / 643, e-mail 546 / 664 / 664, email 130 / 130 / 664.
- Search time: at most 0.2 ms for words. The slowest was wi-f*, 12 ms before and 14 ms after.
- Relevance: the first 20 results overlapped by 95 to 100% for ordinary words and 90 to 100% for prefixes. A search for wi-fi ranks messages with wi-fi above those with wifi.
- Dates, number ranges, codes, state-of-the-art and my-shop.com found the same messages in all three.
- 4.5 MB of random base64url text gave 381 joined words, 11 letters long on average.

What is joined:

- Parts with a digit are left alone, so number ranges, dates, phone numbers and order numbers match as before. covid-19 and covid19 stay different.
- Words with several hyphens are left alone. They are rarely written as one word, and this skips long chains in links.
- A non-breaking hyphen counts as a hyphen, and a line break may follow it. An en dash does not count, because it joins separate words and ranges.
- A word next to @, or next to a dot that touches a letter or digit on its other side, is part of an address and is not joined. from:@myshop does not find my-shop.com, and from:my-shop.com does not find myshop.com. File names follow the same rule: eticket does not find E-Ticket.pdf, but does find E-Ticket_2.pdf.
- A word with a combining mark beside the match is not joined, because only a fragment of it would be.
- A word is not joined when a line break hides a longer chain, as in day-(line break)to-day.
- The index and the query use the same rule. The query also requires that the whole value is one hyphenated word.
- wi-fi* also searches wifi*, so a prefix finds at least what the word finds. wi-f* then finds every word that starts with wif, such as wife.
- Filters and exclusions follow the same rule: -wi-fi excludes what wi-fi finds.

Quotes keep the rule of TASK-212. "wifi" finds only wifi. "wi-fi" finds wi-fi and wi fi, because quotes ignore punctuation, and does not find wifi. This leaves a way to search for one spelling.

On an older index, wi-fi finds wifi too before the rebuild, and wifi finds what it found before. The exclusion -wi-fi therefore already drops messages with wifi there. Snippets come from the stored message, so they do not change. A spelling suggestion can now offer email when the message says e-mail.

Limits: from:my-shop still finds the address of myshop.com, because the value alone does not show that it is an address. wi-fi's does not find wifi. An HTML line break inside a word (wi-<br>fi) is indexed as a space, so it is not joined. Scripts without spaces, such as Thai and Japanese, are not joined. A quoted prefix also finds the joined form: subject:"etick*" finds E-Ticket. Words that differ only by a hyphen also find each other, such as re-sign and resign or co-op and coop. wifi does not find wi fi or wi-fi-enabled. A prefix longer than the stem of a joined word, such as emaili* for e-mailing, does not find it, because joined words have no unstemmed copy. A code made only of letters, such as ABC-DEF, still finds what it found before, and ABCDEF too.
<!-- SECTION:NOTES:END -->
