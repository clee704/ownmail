---
id: TASK-271
title: Open messages faster and without a flash
status: Done
assignee: []
created_date: '2027-01-01 22:36'
updated_date: '2027-01-01 23:00'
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
- [x] #1 A message page computes each sidebar number and the Active matches at most once, and reuses index counts until the index changes
- [x] #2 A sync, label edit or trash action still shows in the sidebar on the next page
- [x] #3 Browsers reuse stylesheets and scripts without asking the server, and fetch a changed file after an update
- [x] #4 The first painted frame of a message page shows the message body and the saved sidebar state, in Chromium and WebKit
- [x] #5 A message page still appears without JavaScript and when the message frame is slow
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
On a real archive, building a message page took 133 to 182 ms before and 15 to 25 ms after. The list took 176 to 195 ms before and 52 ms after.

- Index counts live in IndexMemo, which asks SQLite's data_version whether the index changed. That needs one connection that stays open for the life of the server.
- The page stays hidden (email-hold.js) until the message frame is laid out, at most 400 ms. Browsers keep showing the previous page meanwhile. Without JavaScript nothing is hidden.
- WebKit runs no animation frames while a page is hidden this way, so email-fit.js waits with a timer. With animation frames, a message with a slow image appeared only after the 400 ms limit.
- The sidebar state is applied in the head, as a class on the html element.
- Checked by filming a click with a delayed script in WebKit: the old code drew a header without a message and an open sidebar, the new code goes from the list to the finished message.
<!-- SECTION:NOTES:END -->
