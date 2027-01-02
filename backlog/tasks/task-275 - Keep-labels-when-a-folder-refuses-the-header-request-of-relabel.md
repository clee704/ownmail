---
id: TASK-275
title: Keep labels when a folder refuses the header request of relabel
status: Done
assignee: []
created_date: '2027-01-02 04:57'
updated_date: '2027-01-02 05:14'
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
- [x] #1 A folder whose header request is refused, in full or for one batch, counts as not checked
- [x] #2 relabel --strategy server keeps the labels of such a folder and names it in the summary
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
A refused header request (NO or BAD), also for one batch only, adds the folder to uncertain_folders. relabel --strategy server then keeps its labels and names it. Reproduced with a synthetic server before the change: the label was removed.

Downloads change as well. Such a folder now counts as an error, its saved position stays, and nothing is downloaded from it in that run. Before, its messages were downloaded without a Message-ID, so copies in other folders were archived twice and their labels were incomplete. Copies in other folders are still downloaded. A label folder keeps its position without an error.

Caveat: if a server always refuses the headers of one message, its folder is never downloaded, and each run reports it.
<!-- SECTION:NOTES:END -->
