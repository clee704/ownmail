---
id: TASK-271
title: Open messages faster and without a flash
status: In Progress
assignee: []
created_date: '2027-01-01 22:36'
labels: []
dependencies: []
ordinal: 239000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Opening a message in the web reader is slow, and the page flashes while it opens. Measured on a real archive, most of the server time of a message page goes into numbers around the message: every page counts all mail although only the ungrouped list shows that total, counts trash and labels twice, and matches the Active messages with their archived copies three times. Every page load also asks the server again for each stylesheet and script. In Safari the subject appears one frame before the message, and a collapsed sidebar is drawn open first.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A message page computes each sidebar number and the Active matches at most once, and reuses index counts until the index changes
- [ ] #2 A sync, label edit or trash action still shows in the sidebar on the next page
- [ ] #3 Browsers reuse stylesheets and scripts without asking the server, and fetch a changed file after an update
- [ ] #4 The first painted frame of a message page shows the message body and the saved sidebar state, in Chromium and WebKit
- [ ] #5 A message page still appears without JavaScript and when the message frame is slow
<!-- AC:END -->
