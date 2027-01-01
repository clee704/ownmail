---
id: TASK-263
title: Bound what a mail server can make ownmail hold or compute
status: To Do
assignee: []
created_date: '2027-01-01 17:47'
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
- [ ] #1 Batches of whole messages are built from `RFC822.SIZE` within a byte budget
- [ ] #2 A message over a configured size is skipped and reported, and the download continues
- [ ] #3 The batch download takes the right UID from a fetch line whose flags contain `UID` and a number
- [ ] #4 `role_for_label` on a label of 20,000 `&` returns within 50 ms, and a label over a stated length is not stored
<!-- AC:END -->
