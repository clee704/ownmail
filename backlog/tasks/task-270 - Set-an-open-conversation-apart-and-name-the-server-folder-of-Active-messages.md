---
id: TASK-270
title: Set an open conversation apart and name the server folder of Active messages
status: Done
assignee: []
created_date: '2027-01-01 22:03'
updated_date: '2027-01-01 22:10'
labels:
  - web
dependencies: []
priority: medium
ordinal: 238000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Reported by the maintainer. In the message list, the row of an open conversation looks like the message rows around it, so it is not clear that it heads the messages below it or that a click closes it. Rows of Active messages carry a colored bar but never say why: a draft left in Drafts looks like a message in Inbox, and neither the list nor the reader names the folder. The Active cache already stores the server roles of each message, so only the web pages change.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The row of an open conversation is visibly different from message rows and from the messages it holds, in light and dark mode, on wide and phone screens
- [x] #2 Clicking anywhere on that row outside its checkbox closes the conversation, covered by a browser test
- [x] #3 Rows of Active messages name their folder on the mail server (Inbox or Drafts), and a conversation row names the folders of its matching Active messages
- [x] #4 The reader names the folder of an Active message without opening a menu
- [x] #5 Screen readers get the folder as part of the row's name
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The row of an open conversation has its own background (--ownmail-open) in light and dark mode, and bold participants. Checked in WebKit screenshots at 1180 and 390 pixels wide.

Folder tags come from the roles in the Active cache. A message that is Active without an Inbox or Drafts role, such as scheduled mail, is tagged Active. A conversation row tags only its matching messages, like its count. An archived copy that is also Active shows the server folder too.

The colored bar on Active rows is gone: every row that had it now has a folder tag, which says more.

The JSON and MCP results are unchanged.

test_long_press_on_a_phone_selects_the_matching_messages fails in desktop WebKit, also without this change, because that engine has no Touch constructor. It passes in Chromium, the default engine.
<!-- SECTION:NOTES:END -->
