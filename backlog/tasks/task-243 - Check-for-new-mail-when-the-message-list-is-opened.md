---
id: TASK-243
title: Check for new mail when the message list is opened
status: To Do
assignee: []
created_date: '2026-12-31 22:19'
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
- [ ] #1 Opening the message list, or returning to it, shows the saved list without waiting and starts a download if none is running and the last one finished more than a minute ago
- [ ] #2 When a download finishes while the list is open, new, changed and removed messages appear without a reload; the reading position, selected messages and unsent search text are kept
- [ ] #3 Several tabs or devices that open the list together start at most one download
- [ ] #4 When a download fails or the reader is signed out, the saved list stays usable and the page says that it could not be refreshed
- [ ] #5 Opening the list starts no download when the schedule is Off, unless the maintainer decides otherwise
- [ ] #6 Browser tests cover opening, returning, updating and failure, and the README describes the behavior
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decision to confirm: should opening the list start a download when the schedule is Off? Recommended: no, because Off is the default and now means that ownmail contacts mail servers only on request. The other option is a separate setting.

Starting points: POST /downloads already refuses a second run, but it has no minimum age. The time of the last run is kept in memory, so it is empty after a server restart. static/downloads.js already polls status on focus and pageshow, for Settings only.
<!-- SECTION:NOTES:END -->
