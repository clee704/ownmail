---
id: TASK-286
title: Play an audio attachment opened in its own tab
status: To Do
assignee: []
created_date: '2027-01-02 07:05'
labels:
  - web
dependencies: []
priority: low
type: bug
ordinal: 254000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in TASK-255. The reader sends an attachment that the browser can show with the policy default-src 'none'; sandbox. The browser then refuses to load the sound for its own player, so an audio attachment opened in a new tab stays silent. Downloading it works.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An audio attachment plays in its own tab in Chromium
- [ ] #2 The policy still blocks scripts and requests to other addresses in an attachment
<!-- AC:END -->
