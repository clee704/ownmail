---
id: TASK-275
title: Keep labels when a folder refuses the header request of relabel
status: To Do
assignee: []
created_date: '2027-01-02 04:57'
labels:
  - imap
  - labels
dependencies: []
priority: low
type: bug
ordinal: 243000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in TASK-231 by reading the code; not reproduced.

If a folder opens and lists its messages but refuses the request for their headers, `_get_copies` in `ownmail/providers/imap.py` skips that batch without a message. `relabel --strategy server --apply` then takes the messages for absent from the folder and removes its label. TASK-231 keeps the labels of folders that cannot be opened or searched, but not of these.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A folder whose header request is refused, in full or for one batch, counts as not checked
- [ ] #2 relabel --strategy server keeps the labels of such a folder and names it in the summary
<!-- AC:END -->
