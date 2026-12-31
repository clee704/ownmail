---
id: TASK-243
title: Check for new mail when the message list is opened
status: Done
assignee: []
created_date: '2026-12-31 22:19'
updated_date: '2026-12-31 22:56'
labels:
  - web
  - downloads
dependencies: []
references:
  - ownmail/downloads.py
  - ownmail/static/downloads.js
priority: medium
type: feature
ordinal: 213000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Someone who reads mail in ownmail can miss mail that arrived minutes ago. Downloads run only on a schedule, at most every 5 minutes, or when started from Settings. The message list also never updates itself: only the Settings page follows download status, so the reader must reload the list even after a download has brought in new mail.

Show the saved list at once when the page is opened or returned to, start a download in the background, and update the list when any download finishes.

The download is the existing one for all sources, so new mail appears when that run ends. On a real archive with several accounts, a run that found nothing new took more than 15 seconds. TASK-244 covers shorter checks.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Opening the message list, or returning to it, shows the saved list without waiting and starts a download if none is running and the last one finished more than a minute ago
- [x] #2 When a download finishes while the list is open, new, changed and removed messages appear without a reload; the reading position, selected messages and unsent search text are kept
- [x] #3 Several tabs or devices that open the list together start at most one download
- [x] #4 When a download fails or the reader is signed out, the saved list stays usable and the page says that it could not be refreshed
- [x] #5 Opening the list starts no download when the schedule is Off
- [x] #6 Browser tests cover opening, returning, updating and failure, and the README describes the behavior
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decided by the maintainer on 2026-12-31: opening the list starts no download when the schedule is Off.

Review base: bd92eb6.

Starting points: POST /downloads already refuses a second run, but it has no minimum age. The time of the last run is kept in memory, so it is empty after a server restart. static/downloads.js already polls status on focus and pageshow, for Settings only.

What was built:

- POST /downloads/check starts a download for an opened list. It starts none when the schedule is Off, when one is running, or when the last one finished in the past minute, whether that one succeeded or failed. The check and the start share one lock, so tabs and devices that ask together get one download.
- static/list-refresh.js asks on opening and on every return to the page (focus, visibility, back/forward cache). It then follows the download status, every 3 seconds during a download and every 15 seconds otherwise, and stops while the page is hidden.
- After any finished download it fetches the same page again and replaces only the rows that changed. A changed or removed row that is selected stays as it is until its selection is cleared. An open conversation stays open.
- List rows have a stable key: the first message of the conversation. A new reply therefore updates the row instead of replacing it.
- A failed download shows its reason above the list until one succeeds. A lost connection is shown from the second miss, because one request often fails when a device wakes up.

Limits:

- The server only knows downloads that it started. A download run from a terminal shows after the next one that the server runs, or after a reload.
- The Trash page does not refresh itself.
- While a changed row is selected, the list page is fetched again every 15 seconds.
- A list left open across an upgrade needs one reload before it uses the new version.

Checks: browser tests in tests/test_list_refresh.py pass in Chromium and WebKit. Twenty deliberate breaks of the new code each failed a test. Screenshots of a synthetic list before and after are identical on a desktop and a phone width. An empty list now also has the refresh button.
<!-- SECTION:NOTES:END -->
