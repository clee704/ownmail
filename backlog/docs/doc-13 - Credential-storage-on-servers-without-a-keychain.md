---
id: doc-13
title: Credential storage on servers without a keychain
type: other
created_date: '2026-12-22 17:33'
---

Status: approved by the maintainer on 2026-12-22 and built in TASK-10 as
`ownmail/credential_file.py`.

## Problem

ownmail keeps its secrets through the Python `keyring` package: the Gmail client
credentials and token, the separate cleanup token, and IMAP passwords. A Linux
server without a desktop session usually has no keyring service. Setup then
fails when it saves the first secret, and ownmail offers no other place for it.

## Options

| | For | Against |
|---|---|---|
| A. Encrypted file in ownmail | Works after `pip install`; one file covers every secret; ownmail controls locking and errors | ownmail maintains a small amount of security code |
| B. Document an existing `keyring` backend, `keyrings.cryptfile` | No ownmail code | Last released in November 2022; three more packages to install by hand; its behavior when two processes write is unknown |
| C. Plain file with owner-only permissions | Simplest; needs no passphrase | Any backup or copy of the file exposes the mail account; fails criterion 3 |

Recommendation: A.

## Design for option A

- **Scope.** A `keyring` backend class that reads and writes one encrypted file.
  ownmail already reaches every secret through `keyring`, so `secret_ref` values,
  providers and commands stay as they are.
- **Turning it on.** `credential_store: file` in config.yaml. The system keychain
  stays the default. When no keychain is available, the error names this setting.
  ownmail never switches by itself, so a keychain that is only locked is not
  replaced by a second set of secrets.
- **File.** `~/.config/ownmail/credentials`, or under `XDG_CONFIG_HOME`, with
  mode 0600 in a directory with mode 0700, which ownmail also gives to a directory
  that exists. ownmail refuses a file that others can read. It stays outside the archive, which people copy and back up. Each write
  goes to a temporary file that replaces the old one, under a lock, because a
  scheduled download and the web server can both refresh a token.
- **Encryption.** AES-256-GCM over the whole record set with a new random nonce
  for each write. The key comes from the passphrase through scrypt (N=2^15, r=8,
  p=3, 32 MiB) with a random salt. The file states its version and parameters,
  and they are authenticated with the data. Deriving the key took 1.3 seconds
  once per process on a busy Mac.
- **Dependency.** `cryptography`, which `google-auth` already installs. ownmail
  would name it as a direct dependency.
- **Passphrase.** The first of these that is set:
  1. `OWNMAIL_PASSPHRASE_FILE`, the path of a file with the passphrase. systemd
     credentials and Docker secrets both provide such a file.
  2. `OWNMAIL_PASSPHRASE`, for environments that only offer variables.
  3. A prompt, when a terminal is present.

  There is no command-line option, because other users can read process
  arguments. A scheduled run without a passphrase stops with an error that names
  these choices. Neither the passphrase nor any secret is printed or logged.
  Only the main thread prompts, so a web request never waits for a terminal. The
  sanitizer, Chromium and npm start without the two variables.
- **Lost passphrase.** The secrets cannot be recovered. Delete the file and run
  `ownmail setup` again. Mail is not affected.

## What it protects

It protects copies of the credential file, such as backups, disk images and a
stolen disk that lacks the passphrase. It does not protect against someone who
controls the running account, because a scheduled job must be able to read the
passphrase. systemd's encrypted credentials narrow this by tying the passphrase
to the machine. The documentation would say so.

## Outside this proposal

- Moving secrets between the keychain and the file. Setup stores them again.
- Gmail sign-in on a server without a browser. The OAuth consent step opens a
  browser on the same machine today; IMAP with an app password needs none.
  Whether to support remote consent is a separate decision, because it changes
  the OAuth flow.

## Decisions

The maintainer approved option A, with `cryptography` as a direct dependency, and
the passphrase order above.
