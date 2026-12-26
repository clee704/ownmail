---
id: TASK-209
title: Use local time for date searches everywhere
status: Done
assignee: []
created_date: '2026-12-25 23:57'
updated_date: '2026-12-26 08:17'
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
- [x] #1 Without a time zone setting, before: and after: use the local time zone of the computer in the web reader, the CLI and MCP
- [x] #2 With a time zone setting, all three use that zone
- [x] #3 Tests cover a message near midnight in a zone behind UTC and one ahead of it, and a change to or from daylight saving time
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
- search_timezone in ownmail/config.py reads web.timezone. The CLI search, JSON search, MCP and both exports use it. The web reader keeps its own zone, because Settings can change it while the server runs. An empty or invalid setting means the local zone of the computer.
- parse_query without a zone now means the local zone instead of UTC. The offset is that of the searched date.
- The search bound no longer ends in +00:00. The Active cache stores dates without an offset, so a cached message at exactly midnight sorted before the bound and counted as the previous day.
- download --since and --until are unchanged. They are sent to the mail server as date search terms (Gmail after: and before:, IMAP SINCE and BEFORE), and the server interprets them.
- Tests in test_query.py expected a date without a zone to stay unchanged, which meant midnight UTC, and a bound that ends in +00:00. Both expectations were the old behavior, so they changed. One CLI test needed a config on its mock archive.
- Known limit: a Date header without a usable zone (such as -0000) is indexed as UTC in the Active cache but shown as local time, so such a cached message can be found on a different day from the one shown. The archive reads it as local time in both places.
<!-- SECTION:NOTES:END -->
