---
id: TASK-261
title: Send a stored IMAP password only to the host it was saved for
status: Done
assignee: []
created_date: '2027-01-01 17:47'
updated_date: '2027-01-02 05:29'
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
- [x] #1 A stored IMAP password is sent only to the host it was saved for; for another host the login is refused with a message that names `ownmail setup`
- [x] #2 A password saved before the change keeps working for its own host, and the task notes say how it got bound
- [x] #3 `secret_ref` either selects the stored secret or is removed from the configuration format
- [x] #4 A configuration file that another user owns or can write is refused or reported
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Approved by the maintainer on 2027-01-01.

Storage. The entry imap-password-by-server/<account> holds a JSON object with one password per "<host>:<port>". The keychain and the encrypted file use the same code. Password and server are one entry, so an interrupted write leaves either the old pair or the new pair. The entry imap-password/<account> keeps the last saved password alone. Only earlier versions read it once the new entry exists, so a rollback finds its password; setup writes the new entry first, then this one. KeychainStorage.load_imap_password needs host and port, and it is the only code that reads the password, for download, cleanup, prepare-cleanup, sync-check, relabel, update-labels and the Inbox checks.

Passwords saved before the change. The first sign-in that the server accepts records host and port. A rejected sign-in records nothing. If the record cannot be written, ownmail warns, goes on, and tries again at the next sign-in. Left open, as the maintainer chose: that first sign-in still goes to the server that the configuration names, and a hostile server that accepts it gets the password and is recorded.

Same server. Case and one final dot in the host do not matter. A missing port is 993. Different names of one machine are different servers.

One account on two servers. Each server has its own password. With a password from an earlier version, the first source that signs in gets it, and the other one needs ownmail setup once. A refused source does not stop the other sources of a download.

Setup. It takes the port from the configured source with the same account and host, and asks for the host of a Gmail address when the configuration names another one. Without this, the step that the refusal names would save the password for a server that the source does not use.

Rollback limits. A password that an earlier version saves after a rollback goes only to the old entry. After the next upgrade the recorded password is used, and if the server rejects it, ownmail asks for setup. Sources that the new setup adds have no auth.secret_ref, which earlier versions require.

Configuration file. load_yaml checks each read: the owner must be this user or root, and neither the group nor others may write. Readable by others is fine. A symbolic link is followed; its target gets these checks, and the link must belong to this user or root. The parent folder is not checked, because a file or link that another user puts there belongs to that user. Access control lists are not checked. Windows is skipped. A configuration made under umask 002 is refused until chmod go-w. docs/ has no container image and its systemd and cron examples keep working with a file of the ownmail user or root.

Not covered by the folder decision: another user who can write to the folder can move or hard-link a file of this user to config.yaml.

Review fixes. One lock in the process covers each read-change-write of an entry, and the encrypted file does it under its own lock between processes. With the system keychain, a small window between two processes remains: a sign-in with an old password can replace an entry that setup writes at the same moment. That costs one repeated setup.

The macOS keychain backend deletes an entry before it adds the new content. ownmail therefore writes an entry only if its content changes, and puts the previous content back once if the write fails or is interrupted with Ctrl-C. If the process is killed between the two steps, the entry by server is lost and the old entry counts as a password without a server again. Another process that reads between the two steps sees the same.

If two sources on different servers share one old password and sign in at the same moment, both servers get it once, as in every earlier version.

Setup asks for the port when sources differ only in it. Each link on the way to the configuration file is checked, up to 10 links.

A sign-in reads the entry by server first, and the old entry only if there is none. macOS can refuse access to the old entry alone, and the sign-in does not need it then. After the old entry, it looks for the entry by server again, because setup in another process can write both in between.

Two servers with different mailboxes under one account name still share the download position and the message ids of an archive, which are stored by account. docs/setup.md tells the user to use a separate archive.
<!-- SECTION:NOTES:END -->
