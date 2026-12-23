---
id: TASK-193
title: Remove HTML markup from plain-text bodies in read results
status: Done
assignee: []
created_date: '2026-12-23 18:52'
updated_date: '2026-12-23 19:01'
labels:
  - bug
dependencies: []
priority: medium
ordinal: 166000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Some senders build the plain-text part of a message by copying HTML into it, with Outlook conditional comments, VML buttons, tables and duplicated text. `ownmail read --json` and the MCP tools read_message and read_thread return that part unchanged, so a short message can fill the whole body limit with markup and have its end cut off. Confirmed against a real archive: the markup came from the sender's own plain-text part, and the worst message held more than 50 times as much markup as text.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 When a plain-text part contains Outlook conditional comments and the message also has an HTML part, the returned body has the text without the markup
- [x] #2 Links and addresses written in the text are kept, and a part whose text would be lost is returned unchanged
- [x] #3 Plain-text mail that quotes such markup as its content is returned unchanged
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Only the read commands and MCP tools change. The markup is removed from the plain-text part when the message also has an HTML part whose visible text does not show such markup. A part with a comment that never closes is returned unchanged. In a sample of recent mail from a real archive, no markup was left in the affected bodies, their bracketed links were kept, and all other bodies were identical. Limits: the search index still holds the markup text, because changing it needs an index rebuild, and long tracking links are kept because a reader may need them.
<!-- SECTION:NOTES:END -->
