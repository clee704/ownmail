---
id: TASK-197
title: Keep other sites and forged senders out of the reader
status: Done
assignee: []
created_date: '2026-12-23 22:10'
updated_date: '2026-12-23 22:10'
labels:
  - bug
  - security
dependencies: []
priority: high
ordinal: 170000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The reader could be framed by another site, which could then guess search results from how a page behaves. Links opened from a message sent the reader's address as the referrer. A message with a forged From address loaded remote images if that address was trusted. Relative links in a message pointed at the reader itself.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Every response refuses to be framed by another origin and sends no referrer to other origins
- [x] #2 Remote images of a trusted sender stay blocked, with the reason shown, when the receiving server recorded a DMARC failure
- [x] #3 The user can still load those images by hand
- [x] #4 Links that would resolve against the reader's address are removed from messages
- [x] #5 Attachments whose names hold control characters can be downloaded
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Only a DMARC failure recorded by the receiving server counts; a message without a result keeps the old behavior. Mailing lists that change a message can cause such a failure, so images from trusted senders on those lists need a click.
<!-- SECTION:NOTES:END -->
