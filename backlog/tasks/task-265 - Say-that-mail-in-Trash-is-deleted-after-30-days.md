---
id: TASK-265
title: Say that mail in Trash is deleted after 30 days
status: To Do
assignee: []
created_date: '2027-01-01 17:48'
labels:
  - security
  - docs
  - storage
dependencies: []
priority: low
type: docs
ordinal: 233000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the security audit of 2027-01-01 (storage S7). `serve` and `download` delete trashed mail older than 30 days at every start (`ownmail/web.py:836-838`, `ownmail/cli.py:489-491`). The reconcile command says the opposite: moved mail stays "on disk and restorable until you empty it" (`ownmail/commands.py:2072-2073`), and "Emptying the bin is what makes it permanent" (`ownmail/commands.py:2081-2082`). README and the setup guide do not mention the expiry.

`reconcile --apply` can move many messages at once. Thirty days later the next start deletes their files without a prompt, although the text told the operator they were safe.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The output of reconcile, with and without `--apply`, says that mail in the bin is deleted after 30 days
- [ ] #2 README or the setup guide says that `serve` and `download` delete trashed mail older than 30 days when they start
<!-- AC:END -->
