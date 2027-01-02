---
id: TASK-275
title: Keep labels when a folder refuses the header request of relabel
status: Done
assignee: []
created_date: '2027-01-02 04:57'
updated_date: '2027-01-02 05:42'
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
A refused header request (NO or BAD), also for one batch only, makes the folder uncertain. relabel --strategy server then keeps its labels and names it. Reproduced with a synthetic server before the change: the label was removed.

A download still gets the mail of that folder. It prints the message, counts an error and keeps the saved position, so each run lists the folder again. Messages of a refused batch have no check for copies in other folders: an equal copy is found by its hash, and one with other delivery headers is archived as a second message. A later run knows all of them by their provider ID and downloads none again. If the UIDs are uncertain too, nothing is downloaded from the folder, because an ID could name another message.

Gmail over IMAP downloads from All Mail, which needs no header request. A refused label folder keeps its position and counts no error.

Caveat: messages that are downloaded while headers are refused can miss labels, and a later download does not add them.
<!-- SECTION:NOTES:END -->
