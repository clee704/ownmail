---
id: TASK-209
title: Use local time for date searches everywhere
status: To Do
assignee: []
created_date: '2026-12-25 23:57'
labels:
  - bug
  - search
dependencies: []
priority: medium
ordinal: 182000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
before: and after: mean midnight UTC unless a time zone is passed. Only the web reader passes one, and only when the time zone setting is filled in. The CLI, MCP and a web reader with the default setting compare UTC dates, while the web reader shows local dates. A message from the evening of December 31 in a zone behind UTC is therefore missed by before:2026-01-01. Gmail finds it. Found on 2026-12-25 by running the same searches in ownmail, Gmail and Apple Mail on one real archive.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Without a time zone setting, before: and after: use the local time zone of the computer in the web reader, the CLI and MCP
- [ ] #2 With a time zone setting, all three use that zone
- [ ] #3 Tests cover a message near midnight in a zone behind UTC and one ahead of it, and a change to or from daylight saving time
<!-- AC:END -->
