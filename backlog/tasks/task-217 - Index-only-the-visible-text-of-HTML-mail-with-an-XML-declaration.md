---
id: TASK-217
title: Index only the visible text of HTML mail with an XML declaration
status: To Do
assignee: []
created_date: '2026-12-26 09:17'
labels:
  - search
  - parser
dependencies: []
priority: medium
ordinal: 188000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
lxml refuses a decoded HTML string that starts with an XML encoding declaration, such as XHTML mail. The regex fallback then indexes text that is not shown, such as the page title and noscript content. Reproduced: the same body gives 'bodyword' without the declaration and 'TITLEWORD NOSCRIPTWORD bodyword' with it. Existing mail benefits only after an index rebuild.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A body with an XML encoding declaration gives the same text as the same body without it
- [ ] #2 A test covers the declaration with a charset that differs from the header
<!-- AC:END -->
