---
id: TASK-274
title: Take old server Trash and Spam out of the sidebar
status: Done
assignee: []
created_date: '2027-01-01 23:02'
updated_date: '2027-01-01 23:19'
labels: []
dependencies: []
priority: low
ordinal: 242000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The sidebar can show 'Trash (server)' above 'Trash'. The first is a search for messages in the archive that older versions downloaded from the server's Trash. The second is the place for messages deleted in ownmail. ownmail has not downloaded server Trash or Spam since TASK-14.1, so the first entry never changes, but it looks like a second, unfinished Trash. doc-9 calls it transitional and expects reconcile to remove it, which is unsafe until TASK-273 is done.

Recommended: show neither Trash (server) nor Spam in the sidebar. The messages stay in the archive, role:trash and role:spam still find them, and verify still reports them. Alternative: keep the entries, and delete the old messages in the web reader, after which the entries disappear. Waits for the maintainer's choice.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The sidebar shows one Trash, the one for messages deleted in ownmail
- [x] #2 role:trash and role:spam still find the old messages, and the search help says so
- [x] #3 doc-9 records the decision
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The maintainer chose to remove both entries. The icon of Spam had no other use and is gone too. A message that carries the label still shows 'Trash (server)' or 'Spam' in its details.
<!-- SECTION:NOTES:END -->
