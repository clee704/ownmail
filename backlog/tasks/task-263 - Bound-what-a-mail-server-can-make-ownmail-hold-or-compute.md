---
id: TASK-263
title: Bound what a mail server can make ownmail hold or compute
status: Done
assignee: []
created_date: '2027-01-01 17:47'
updated_date: '2027-01-02 05:10'
labels:
  - security
  - imap
dependencies: []
priority: low
type: bug
ordinal: 231000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the security audit of 2027-01-01 (secrets 6, 7; storage S5).

- Message sizes. A fetch asks for 25 whole messages (`ownmail/providers/imap.py:32`, `ownmail/providers/imap.py:1376`) and keeps the whole answer in memory. `RFC822.SIZE` is compared only afterwards. A server, or a sender of 25 very large messages, can make one batch need more memory than a small host has, on every run (suspected; the handling in `imaplib` was not run).
- UID. The batch download takes the UID from the first `UID <n>` in the fetch line (`ownmail/providers/imap.py:1398`). A flag can have the name `UID`, so a message could be saved under the ID of another one. The live path removes `FLAGS (...)` first (`ownmail/providers/live_imap.py:258`). No server was seen to send such a line.
- Labels. `re.sub("&([^-]*)-", ...)` in `ownmail/roles.py:281` is quadratic in the number of `&`. `role_for_label` on a label of 20,000 `&` took 4.4 s, and role lookups run for stored labels on each page and search. That the IMAP provider stores a folder name of this length is suspected.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Batches of whole messages are built from `RFC822.SIZE` within a byte budget
- [x] #2 A message over a configured size is skipped and reported, and the download continues
- [x] #3 The batch download takes the right UID from a fetch line whose flags contain `UID` and a number
- [x] #4 `role_for_label` on a label of 20,000 `&` returns within 50 ms, and a label over a stated length is not stored
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
**Batches.** `content_batches` splits messages by count and `RFC822.SIZE`, with 32 MB for one batch. The download, the refresh of Active mail, `prepare-cleanup` and the search for moved messages use it. The caller splits, because it holds all contents of a batch until they are saved. A plain IMAP download makes no extra request, because its scan already reads the sizes. Gmail over IMAP and Active refreshes ask once for up to 500 messages of a folder. A message without a reported size is alone in its batch.

**Limit.** `max_message_mb` is for IMAP sources and is 200 by default. That is more than the message limits of the large mail services as known when this was written; they were not checked again. The limit uses the size that the server reports. A server that reports no size or a wrong one can still send one larger message, and `imaplib` holds it.

**A skipped message** counts as an error. The stored position then does not change, so a higher limit gets the message. The cost is that each run until then lists again all mail after that position, and everything if no run has finished yet.

**Cleanup** has no limit of its own. It reads only messages that are in the archive, or that have the same headers as one of them. A message that was never saved has no index entry, so cleanup never selects it and it stays on the server.

**Labels.** An IMAP folder name over 1000 characters is not stored as a label. The message is saved without it and the run names the folder once. `relabel` follows the same rule. An encoded name with an unfinished part is now kept as it is, where earlier a valid part before it was decoded.
<!-- SECTION:NOTES:END -->
