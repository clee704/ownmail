---
id: TASK-176
title: Move the sanitizer to jsdom 31
status: To Do
assignee: []
created_date: '2026-12-22 13:10'
labels:
  - parser
dependencies: []
priority: low
ordinal: 149000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
jsdom 26, 27.4 and 29 place text written directly inside a table after that table. The HTML standard and jsdom 31 place it before the table, so a malformed message can show such text in the wrong order. Found while comparing sanitizer output for TASK-172.

jsdom 31 also sanitized large synthetic messages about four times faster than jsdom 27.

What it needs: jsdom 31 requires Node.js 22.22.2, 24.15 or 26, while CI runs Node.js 20 and the README accepts any supported LTS release. jsdom 28 removed ResourceLoader, which the browser shell and home screen recovery tests use.

Recommendation: raise CI to a supported Node.js release, state the minimum versions in the README and docs/setup.md, port the test helpers, then compare sanitizer output as TASK-172 did.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Text placed directly inside a table keeps the order that browsers show
- [ ] #2 The README states the minimum Node.js versions and CI runs one of them
- [ ] #3 Sanitizer output is compared before and after, and each difference is explained
<!-- AC:END -->
