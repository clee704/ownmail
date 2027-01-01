---
id: TASK-261
title: Send a stored IMAP password only to the host it was saved for
status: To Do
assignee: []
created_date: '2027-01-01 17:47'
labels:
  - security
  - imap
  - config
dependencies: []
priority: low
type: bug
ordinal: 229000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the security audit of 2027-01-01 (secrets 1, 9). Needs sign-off from the maintainer because it changes credential handling, and it lands through a pull request.

The stored IMAP password is keyed by the account alone (`ownmail/keychain.py:242`). At login ownmail loads it by account and sends it to the host in the configuration (`ownmail/providers/imap.py:393-399`). Without `--config`, a `config.yaml` in the working folder is loaded (`ownmail/config.py:40`). A configuration file placed in a folder where the owner later runs ownmail can therefore name the account with another host, and the password goes to that host. The owner and the mode of the configuration file are not checked.

`secret_ref` is validated (`ownmail/config.py:301`) and never used. It looks like a binding between a source and a secret, and it binds nothing.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A stored IMAP password is sent only to the host it was saved for; for another host the login is refused with a message that names `ownmail setup`
- [ ] #2 A password saved before the change keeps working for its own host, and the task notes say how it got bound
- [ ] #3 `secret_ref` either selects the stored secret or is removed from the configuration format
- [ ] #4 A configuration file that another user owns or can write is refused or reported
<!-- AC:END -->
