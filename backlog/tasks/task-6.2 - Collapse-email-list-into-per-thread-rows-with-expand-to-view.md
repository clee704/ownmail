---
id: TASK-6.2
title: Collapse email list into per-thread rows with expand-to-view
status: In Progress
assignee: []
created_date: '2026-07-24 04:59'
updated_date: '2026-12-22 15:01'
labels: []
milestone: m-3
dependencies:
  - TASK-6.1
parent_task_id: TASK-6
priority: low
ordinal: 32000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Once thread grouping exists (TASK-6.1), collapse the search/list views to one row per thread (subject, participant summary, most-recent snippet/date, message count), expanding to individual messages on click - similar to Gmail/most modern clients. Needs explicit decisions on: how a thread interacts with label: and role: searches and sidebar navigation (show the thread if any message matches, Gmail-style?), how bulk selection to the local bin applies at thread granularity (whole thread vs. single message, probably both), and how Active rows group with archived rows. There is no unread badge: TASK-5.3 decided ownmail does not archive read state.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 List/search views show one row per thread by default, not one row per message
- [ ] #2 A thread row expands to show its individual messages
- [ ] #3 Bulk actions (trash, etc.) have defined, tested behavior at both thread and individual-message granularity
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Preview on branch feat/conversation-view, not approved and not merged.
1. Done: group search matches by stored thread membership, with paging over conversations.
2. Done: conversation rows, expansion, selection scope, whole-conversation action and the setting.
3. Next: the maintainer decides the choices listed in the notes. Then adjust, tick the criteria and land, or drop the branch.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built as a preview for the maintainer to approve, change or drop. The criteria stay unticked until then; the tests named below cover each of them.

What is built
- ownmail/conversations.py groups search matches by thread_members (doc-11). A conversation is listed when any message matches. Messages in ownmail's Trash are left out, and a cached copy of an archived message counts once. (#1, tests/test_conversations.py)
- A row shows participants, message count ("2 of 5" when only some match), and the subject, date and snippet of the newest matching message. Single messages keep today's row markup.
- A row opens in place and loads its messages from GET /conversation/<id>. Returning from a message, by the back link or the browser, reopens the rows that were open and restores the scroll position. (#2, tests/test_conversation_lists.py)
- Selecting a row selects its matching archived messages, and the bar counts messages. Messages can be selected one by one in an open row. "Move whole conversation to trash" is a separate button in the open row. Both use the existing /trash-bulk route. Active messages stay unselectable, and the confirmation says how many stay on the server. (#3, same file)
- web.conversations in config.yaml, also on the Settings page, switches back to one row per message. It is on by default.
- No change to the schema, FTS, JSON output, command line, export or MCP tools. The expanded messages are tested to be the ones read_thread returns, in the same order.

Choices that need approval, with the recommendation
1. A conversation with a matching Active message lists above archived ones, as Active messages do today, so an older conversation can stand above a newer one. Keep.
2. The row shows the subject of its newest matching message, including "Re:". Keep.
3. The "Match" tag appears only when some messages do not match. Keep.
4. The whole-conversation action is only in the open row, so its messages are visible before they move. It is not in the selection bar. Keep.
5. Copies of one message in two accounts count as two messages, and the open row names each account. A shared Message-ID does not prove a copy (TASK-6.1). Keep.
6. The setting is stored in config.yaml like page size and applies to every device, unlike density, which each browser stores. Keep.
7. Undated messages, which lists leave out, appear in an open conversation, and the whole-conversation action moves them. Keep.
8. Every page reads all matches to group them and give an exact total; see the measurements. Keep, and revisit if a large archive feels slow.

Measurements
Median time for a full page through the web route, 50 rows, current view then conversations. Synthetic mail, half of it in conversations, on a machine under other load.

| View | 20,000 messages | 100,000 messages |
|---|---|---|
| All Mail, first page | 35 / 100 ms | 157 / 651 ms |
| All Mail, deep page (90%) | 49 / 95 ms | 227 / 611 ms |
| Label on 10% of mail, first page | 38 / 51 ms | 164 / 222 ms |
| Word in 5% of mail, first page | 37 / 47 ms | 149 / 202 ms |
| Common word, first page | 40 / 80 ms | 178 / 520 ms |
| Common word, deep page (90%) | 86 / 84 ms | 908 / 525 ms |

No schema change is needed at 20,000 messages. If the scan becomes too slow, newest-first lists can stop reading once the page is full. The existing date index returned the newest 200 rows in about 1 ms, deep pages would gain less, and the exact total would be lost. That needs no schema change either. A covering index on the date, Trash and ID columns would shorten the full scan and needs sign-off; its effect was not measured.

Limits
- An archive that never ran `ownmail rebuild --threads-only` shows older mail as single messages (docs/archive.md).
- After a trash action the list reloads with every conversation closed.
- Sidebar counts still count messages.
- In WebKit the new browser tests pass except two that depend on the engine: Tab skips buttons unless Option is held, and its desktop build has no Touch constructor for the synthetic long press. The keyboard test passes with Option+Tab. No physical phone was used.
- Shift-click range selection does not work, before or after this change: TASK-182.

Before merging: master now has TASK-182 (shift-click range selection), which calls the row checkbox handler on click instead of change. Expect conflicts in _email_list.html and the TASK-182 file. Also change onchange to onclick on the checkboxes in _message_row.html and the conversation row; git does not flag _message_row.html.
<!-- SECTION:NOTES:END -->
