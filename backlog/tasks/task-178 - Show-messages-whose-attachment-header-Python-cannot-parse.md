---
id: TASK-178
title: Show messages whose attachment header Python cannot parse
status: To Do
assignee: []
created_date: '2026-12-22 13:33'
labels:
  - parser
dependencies: []
priority: low
ordinal: 151000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The message page and the JSON output fail when an attachment name decodes to a surrogate outside U+DC80 to U+DCFF, for example filename*=utf-7''a+2AA-b.txt. The index leaves the name out, and an attached message with such a header is missing from the page. Found while working on TASK-175 with synthetic messages; the behavior is older.

Cause: Python's header parser raises UnicodeEncodeError while reading Content-Disposition or Content-Type, so get_content_disposition() raises in is_attachment, before the replacement that TASK-175 added.

Recommendation: give the five message_from_* calls that use email.policy.default one shared policy whose header factory catches this error.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A synthetic message with such an attachment name is displayed, indexed and returned as JSON with its body and attachment
<!-- AC:END -->
