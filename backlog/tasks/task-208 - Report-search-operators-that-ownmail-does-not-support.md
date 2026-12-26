---
id: TASK-208
title: Report search operators that ownmail does not support
status: Done
assignee: []
created_date: '2026-12-25 23:57'
updated_date: '2026-12-26 07:14'
labels:
  - search
dependencies: []
priority: medium
ordinal: 181000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Gmail operators that ownmail lacks are searched as plain words, so newer_than:7d, older_than:1y, larger:5M, in:sent, category:promotions, cc: and bcc: usually return nothing, without an explanation. Some others give a misleading error: has:drive reports "Empty parentheses" and is:unread reports an unknown ownership state. before:2024/01/01, which is how Gmail writes dates, is rejected. Found on 2026-12-25 by running the same searches in ownmail, Gmail and Apple Mail on one real archive.

Say that the operator is not supported, and name the ownmail form when there is one, such as role:sent for in:sent and to: for cc:. Accept dates with slashes. A word with a colon that is not a known Gmail operator stays a plain word.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each operator above gives a message that names it as unsupported, in the web reader, the CLI and MCP
- [x] #2 The message names the ownmail equivalent when there is one
- [x] #3 before: and after: accept YYYY/MM/DD
- [x] #4 Text with a colon that is not a known operator, such as a URL or a time, is searched as before
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
One table in query.py holds the operators in Gmail's search help that ownmail lacks. parse_query returns the error, and the web reader, CLI, JSON and MCP already show parse errors, so none of them needed a change.
Decisions:
- A quoted phrase such as "in:sent" stays a text search, and each message says so.
- A negated operator gets the negated equivalent: -in:sent names -role:sent.
- An operator with an empty value, such as cc: or size:, is an error too, like from: with no value.
- in:inbox names is:active, because stored INBOX labels can be out of date. is:active also includes unfinished outgoing mail.
- in: with another name suggests label:. category: names the CATEGORY_ label, which only the Gmail API supplies.
- list: and deliveredto: name to:, which reads only To, Cc and Bcc. Mail whose list or delivery address is in other headers is not found.
- has: with any value other than attachment is an error. It was ignored when the search had other terms.
- is: with a value that Gmail does not have keeps the ownership state error.
<!-- SECTION:NOTES:END -->
