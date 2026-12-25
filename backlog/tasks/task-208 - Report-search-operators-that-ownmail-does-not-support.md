---
id: TASK-208
title: Report search operators that ownmail does not support
status: To Do
assignee: []
created_date: '2026-12-25 23:57'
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
- [ ] #1 Each operator above gives a message that names it as unsupported, in the web reader, the CLI and MCP
- [ ] #2 The message names the ownmail equivalent when there is one
- [ ] #3 before: and after: accept YYYY/MM/DD
- [ ] #4 Text with a colon that is not a known operator, such as a URL or a time, is searched as before
<!-- AC:END -->
