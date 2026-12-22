---
id: TASK-161
title: Search recall tests against Gmail and Apple Mail behavior
status: In Progress
assignee: []
created_date: '2026-12-11 22:27'
updated_date: '2026-12-22 11:16'
labels:
  - search
  - testing
dependencies: []
priority: medium
ordinal: 134000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Search must not miss mail that is in the archive. Build a synthetic recall corpus of queries and messages where Gmail or Apple Mail would find a match, then assert ownmail search returns each one. Cover at least: word prefixes and partial words, case and diacritic folding, CJK and other unspaced scripts, sender and recipient display names and partial addresses, RFC 2047 encoded subjects, quoted-printable and base64 bodies, HTML-only bodies, attachment file names, and tokens with punctuation such as order numbers, URLs and hyphenated words. Record each documented Gmail and Apple Mail behavior the corpus relies on, with its source. A query that misses is a bug to file, or a deliberate difference to document.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A synthetic recall corpus with one case per behavior above runs in the normal suite
- [ ] #2 Each case cites the Gmail or Apple Mail behavior it models
- [ ] #3 Every miss is fixed, filed as its own task, or documented as an intended difference
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Probe ownmail search with invented messages through import_email and EmailArchive.search, and compare with official Gmail, Vault and Apple Mail documentation.
2. Fix misses that need only a small change in ownmail/query.py, with tests.
3. File a task and a doc-4 row for each remaining miss, stating options and a recommendation.
4. Add tests/test_search_recall.py: one cited case per behavior, strict xfail for filed misses, and explicit cases for intended differences.
<!-- SECTION:PLAN:END -->
