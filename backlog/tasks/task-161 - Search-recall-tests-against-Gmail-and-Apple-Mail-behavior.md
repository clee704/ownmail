---
id: TASK-161
title: Search recall tests against Gmail and Apple Mail behavior
status: Done
assignee: []
created_date: '2026-12-11 22:27'
updated_date: '2026-12-22 11:24'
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
- [x] #1 A synthetic recall corpus with one case per behavior above runs in the normal suite
- [x] #2 Each case cites the Gmail or Apple Mail behavior it models
- [x] #3 Every miss is fixed, filed as its own task, or documented as an intended difference
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Probe ownmail search with invented messages through import_email and EmailArchive.search, and compare with official Gmail, Vault and Apple Mail documentation.
2. Fix misses that need only a small change in ownmail/query.py, with tests.
3. File a task and a doc-4 row for each remaining miss, stating options and a recommendation.
4. Add tests/test_search_recall.py: one cited case per behavior, strict xfail for filed misses, and explicit cases for intended differences.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The corpus is tests/test_search_recall.py. Each case names the documented behavior it models with its URL, or says that none is documented. Neither Google nor Apple documents accent folding, matching inside unspaced scripts, or MIME decoding.

Fixed in ownmail/query.py: words with punctuation such as can't, R&D and 50% (previously an FTS5 syntax error), to:@domain, *@domain in from: and to:, and filename: as another name for attachment:. On a synthetic index of 20,000 messages, queries that worked before take the same time, and the newly working ones took under 15 ms.

Filed, each with strict xfail cases: TASK-162 (UTF-8 bodies in unlisted scripts), TASK-163 (HTML without whitespace), TASK-164 (HTML part beside a plain stub), TASK-165 (words inside unspaced text), TASK-166 (accents and Unicode forms), TASK-167 (prefixes and stemming), TASK-168 (groups and leading exclusions). TASK-162 to TASK-166 change indexed text, so existing mail benefits only after a full index rebuild.

Intended differences, pinned in DIFFERENCES: a prefix needs *, a file name written as one word matches only from its start, attachment contents and link targets are not indexed, to: covers Cc and Bcc instead of cc: and bcc:, and from: takes no space before its value.

Verified in a temporary copy: undoing each query fix, removing stemming, accent folding, Cc, attachment names, MIME decoding or HTML stripping each failed the matching cases, and a trial fix for TASK-163 turned its xfails into failures.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added a cited recall corpus to the normal suite, fixed the misses that query parsing could fix, and filed TASK-162 to TASK-168 for the rest. The full pre-push gate passed.
<!-- SECTION:FINAL_SUMMARY:END -->
