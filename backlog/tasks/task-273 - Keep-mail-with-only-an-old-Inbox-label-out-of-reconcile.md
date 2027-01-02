---
id: TASK-273
title: Keep mail with only an old Inbox label out of reconcile
status: Done
assignee: []
created_date: '2027-01-01 23:02'
updated_date: '2027-01-02 05:00'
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
- [x] #1 With the default download filter, reconcile does not move a message whose only rejected labels are INBOX or DRAFT, and the report counts these messages separately
- [x] #2 reconcile still moves mail whose only place was server Trash or Spam
- [x] #3 The documentation of reconcile says what happens to old Inbox and Drafts mail
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The maintainer decided on 2027-01-01: reconcile leaves old Inbox and Drafts mail where it is, and no option moves it. This replaces the TASK-25 case of sweeping a once fully downloaded Inbox after the filter is narrowed.

- A message stays when every rejected label resolves to the role of a roles.STALE_STATE_LABELS entry. Roles are used so that IMAP names such as Entwürfe, INBOX.Drafts and [Gmail]/Drafts count too. The sidebar still matches the exact labels.
- The report counts these messages on their own line, in the dry run and with --apply. A message that also has a real label stays in the existing 'filed elsewhere' group.
- Naming the Inbox or Drafts folder in exclude_folders does not make its mail movable. A Gmail user label called Drafts is an ordinary label and can still be swept.
- INBOX or DRAFT together with a server Trash or Spam label and no real label is still moved, as before: the later place is the server Trash, and criterion 1 covers only messages without such a label.
- The report, the command help and the verify hint said that the bin keeps mail until it is emptied. A download deletes it after 30 days, so the texts now say so.
<!-- SECTION:NOTES:END -->
