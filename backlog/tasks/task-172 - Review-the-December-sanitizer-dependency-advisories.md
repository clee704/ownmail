---
id: TASK-172
title: Review the December sanitizer dependency advisories
status: To Do
assignee: []
created_date: '2026-12-22 12:20'
labels:
  - security
dependencies: []
priority: medium
ordinal: 145000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
npm audit on ownmail/sanitizer lists high-severity advisories for DOMPurify up to 3.4.18, parse5 7.0.0 to 8.1.0 (through jsdom 26), source-map-js up to 1.2.1 and ws up to 8.22.2. Found while working on TASK-158, which left the runtime packages alone.

From the advisory titles, the DOMPurify issues need options the worker does not set (IN_PLACE, SAFE_FOR_TEMPLATES or an XHTML parser type). The parse5 denial of service (GHSA-wp8c-jm64-5g84) may be reachable, because the worker parses message HTML with jsdom. npm offers only a new jsdom major version for it. Neither point has been tested.

Assess reachability as TASK-67 did, then raise the floors that need it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each advisory is recorded with its reachability from the sanitizer worker
- [ ] #2 Reachable advisories are fixed, and sanitizer output is compared before and after
<!-- AC:END -->
