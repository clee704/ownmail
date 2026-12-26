---
id: TASK-224
title: 'Search one field for several words with subject:(foo bar)'
status: Done
assignee: []
created_date: '2026-12-26 16:56'
updated_date: '2026-12-26 16:58'
labels:
  - search
dependencies: []
priority: medium
ordinal: 194000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-212 makes quotes exact, so subject:"foo bar" no longer finds other forms of the words, and the only other way is to repeat the filter: subject:foo subject:bar. Gmail accepts subject:(foo bar), which ownmail rejects with 'Empty value'. The maintainer asked for this form on 2026-12-26.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 subject:, from:, to: and attachment: (and their other names) accept a group in which every word is searched in that field, in any form and order
- [x] #2 OR, a minus sign, NOT, quotes, a trailing * and nested groups work inside the group, and -subject:(...) excludes it
- [x] #3 An empty group is an error, and so is a complete address in a group, as in other parentheses
- [x] #4 README and the search help show the form
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
A group after a text filter turns its plain words and quoted phrases into filters of that field, so the rest of the parser and the database need no change and no index rebuild is needed. The words need not be next to each other. label:, has:, after: and before: take no group.

A complete address in a group, such as from:(a@example.com OR b@example.com), is still rejected, because addresses filter the whole search.

A second review found that the first version checked for empty groups too early: subject:(NOT "") returned every message and subject:(() hotel) was rejected. The check now runs where a group closes. A group parses like the same query with the filter written before each term, so an empty value anywhere in it is an error.
<!-- SECTION:NOTES:END -->
