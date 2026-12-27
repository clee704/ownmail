---
id: TASK-227
title: Show one result for a message with labels that differ only in case
status: Done
assignee: []
created_date: '2026-12-27 00:26'
updated_date: '2026-12-27 15:07'
labels:
  - search
dependencies: []
priority: low
ordinal: 197000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
label: ignores case, and the query joins the label table, so `label:Topic` returns a message twice if it has both the labels Topic and TOPIC. Reproduced with a synthetic archive. Found in the review of TASK-216; older than that change for messages with a date.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Such a message appears once in the web interface, the command line, JSON and MCP, with pages of the right size
- [x] #2 Sidebar counts match the number of results
- [x] #3 Search time for a common label does not grow noticeably on a large synthetic archive
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Reproduce with tests: one message with labels Topic and TOPIC, in database search, paging and sidebar counts.
2. Change only the label predicate in ArchiveDatabase.search so that a message matches once, and count case variants in get_label_counts as search finds them.
3. Compare query plans and times before and after on a large synthetic archive.
4. Run the targeted tests, the smoke tests and the pre-push gate from 3f68d53.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The search joined one row per label, so a message with several matching spellings came back once for each. The join now keeps one matching label per message. The web interface, the command line, JSON and MCP all use this search. Export, the conversation list and searches that include Active mail already listed each message once.

Each spelling keeps its own sidebar entry, and its count now covers the messages of all spellings, because that is what a click finds. Stored labels do not change.

Speed: compared on a synthetic archive with 200,000 messages and a label on 80% of them. The query plans start from the same tables and indexes as before, plus one primary key lookup per matching label. The first page of the common label took about 70 ms instead of 45 ms, and the largest increase was about 45 ms, for a label on every message. A label together with a sender, a date or words took about as long as before. Two alternatives were slower: a subquery cost 20 to 40 ms more when a sender or a rare word narrows the search, and a test per message took over 500 ms for a rare label. The sidebar counts take no extra step unless labels differ only in case. With two spellings of the common label they took about 145 ms instead of 35 ms.

Checks: new tests cover pages in every sort order, the command, JSON, MCP, both web lists and the counts. All fail without the fix.
<!-- SECTION:NOTES:END -->
