---
id: TASK-273
title: Keep mail with only an old Inbox label out of reconcile
status: To Do
assignee: []
created_date: '2027-01-01 23:02'
labels: []
dependencies: []
priority: medium
ordinal: 241000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Older versions downloaded mail on arrival, so those messages carry an INBOX or DRAFT label that means 'was there when downloaded'. TASK-25 calls them real mail, correctly archived, and roles.STALE_STATE_LABELS keeps the label out of the sidebar for that reason. reconcile still reads the label as a reason to remove the message. With --apply it moves every message without another label to Trash, where it is permanently deleted after 30 days. A dry run against a real archive found more old Inbox mail than server Trash mail. An operator who follows the hint of verify to clean up trash and spam would lose it.

TASK-25 sweeps Inbox mail on purpose for someone who once downloaded the whole Inbox and later narrowed the filter. Decide whether that case needs an explicit option.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With the default download filter, reconcile does not move a message whose only rejected labels are INBOX or DRAFT, and the report counts these messages separately
- [ ] #2 reconcile still moves mail whose only place was server Trash or Spam
- [ ] #3 The documentation of reconcile says what happens to old Inbox and Drafts mail
<!-- AC:END -->
