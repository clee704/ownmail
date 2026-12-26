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
- [ ] #1 wi-fi finds messages that contain only wifi
- [ ] #2 The notes record whether wifi finds messages that contain only wi-fi, and why
- [ ] #3 Number ranges, dates, phone numbers and order numbers with hyphens find the same messages as before
<!-- AC:END -->
