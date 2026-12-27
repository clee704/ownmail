---
id: TASK-216
title: Say when a search leaves out messages without a date
status: Done
assignee: []
created_date: '2026-12-26 09:17'
updated_date: '2026-12-27 00:09'
labels:
  - search
dependencies: []
priority: medium
ordinal: 187000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Search leaves out archived messages whose date ownmail could not read, and gives no hint that it did. A user who searches for words from such a message concludes that it is not in the archive. Only `ownmail list-unknown` shows these messages. Reproduced with a synthetic message that has no usable Date header.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A search that leaves out matching messages without a date says so on the command line, in the web reader and in JSON output, or includes them
- [x] #2 The message tells the user how to see them
- [x] #3 Searches with a date filter still leave them out
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Search now includes messages without a readable date, so no notice is needed. The rule that left them out came with the --include-unknown idea; the command line never had that option, although list-unknown told users to use it. The include_unknown parameter is removed.

- Date orders list undated messages after the dated ones, oldest or newest first. With Active mail, this holds within the Active part and within the archived part. Relevance order ignores dates, as before.
- A conversation takes its place and its shown date from its newest dated match; one with only undated matches comes last.
- Equal dates now have a fixed order, so pages neither repeat nor skip undated messages.
- before: and after: leave undated messages out, also negated: -after:2024-01-01 means before that date, which is not known of an undated message. OR and parentheses around a date filter remain an error; beside an OR of words, the filter applies to all of the search.
- Sidebar counts include undated messages, because a count is the number of results of its link.
- The web lists show the first word of an unreadable Date header, as before, and "No date" when there is none. The command line and JSON show the header as written, and the command line shows (no date) when there is none.
- Messages captured from the Active cache without a readable date have their capture time as date, so they are not undated in search. The README and the search help say so.
- mbox and PDF export still leave them out, as the README says.
- On a synthetic archive of 50,000 messages, 200 of them undated, search times did not change beyond noise and the date indexes are still used. No schema or index change.
<!-- SECTION:NOTES:END -->
