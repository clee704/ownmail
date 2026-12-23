---
id: TASK-196
title: Bound the work one crafted message can cause
status: Done
assignee: []
created_date: '2026-12-23 22:10'
updated_date: '2026-12-23 22:10'
labels:
  - bug
  - security
dependencies: []
priority: high
ordinal: 169000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
One crafted message could hold the reader for minutes or use a lot of memory: repeated cid: images, very long address headers, deeply nested MIME parts, and input that made several regular expressions quadratic.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Inline images stop at a fixed total size per message and the text stays readable
- [x] #2 Only image types that the archive already serves inline are inlined
- [x] #3 Headers of any length are read without dropping a recipient
- [x] #4 The link, address list, srcset, CSS comment and HTML fallback patterns take time proportional to their input
- [x] #5 A message with more nested parts than the limit still opens
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Limits: 12 MiB of inline data per message, 4096 characters for Python's structured header parser, 32 nested MIME levels. Inline SVG no longer shows. Two costs remain: deeply nested HTML can hold the sanitizer until its 5-second limit, and many headers just under the limit cost about 0.3 seconds each.
<!-- SECTION:NOTES:END -->
