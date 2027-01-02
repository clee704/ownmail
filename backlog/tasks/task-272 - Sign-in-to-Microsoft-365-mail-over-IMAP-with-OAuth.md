---
id: TASK-272
title: Sign in to Microsoft 365 mail over IMAP with OAuth
status: Done
assignee: []
created_date: '2027-01-01 22:38'
updated_date: '2027-01-02 04:56'
labels:
  - imap
  - setup
  - security
dependencies: []
references:
  - >-
    https://learn.microsoft.com/en-us/exchange/client-developer/legacy-protocols/how-to-authenticate-an-imap-pop-smtp-application-by-using-oauth
  - >-
    https://learn.microsoft.com/en-us/entra/identity/enterprise-apps/manage-app-consent-policies
priority: low
type: feature
ordinal: 240000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Requested by the maintainer on 2027-01-01.

ownmail signs in to an IMAP server with a password only. Exchange Online no longer accepts passwords for IMAP. Before sign-in, its server lists `AUTH=XOAUTH2` and `LOGINDISABLED`. Mail on Microsoft 365 can therefore be downloaded only after it is forwarded to another account.

The existing IMAP provider can stay. The new part is the Microsoft sign-in: get a token in the browser, store and renew it, and pass it to the server with SASL XOAUTH2. The password sign-in is in `ImapProvider.authenticate()` (`ownmail/providers/imap.py`), in the connection test of setup (`ownmail/cli.py`) and in the IMAP password functions of `ownmail/keychain.py`. `imaplib` already supports XOAUTH2 through `authenticate()`, which `Connection` does not wrap yet. Microsoft documents the scope `https://outlook.office.com/IMAP.AccessAsUser.All`, `offline_access` for renewal, and the same method for Outlook.com accounts.

**Limit on who can use it.** An organization decides which apps its users may approve. Microsoft's current default setting does not let users approve `IMAP.AccessAsUser.All` themselves, except for a short list of mail clients. ownmail is not on that list, so many work and school accounts need approval from an administrator first. An organization can also turn IMAP off for a mailbox. A Microsoft Graph provider would meet the same limit, because the default setting covers `Mail.Read` too.

**Needs sign-off from the maintainer** before the code is written, because it adds an OAuth flow and a stored credential. It lands through a pull request. Decide first:

- App registration: each owner registers an app with Microsoft and gives ownmail its client ID, as the Gmail API setup does today (recommended), or ownmail ships one client ID that the maintainer registers and keeps.
- Browser flow: authorization code with a local redirect, as for Gmail (recommended), or device code, which also works on a server without a browser.

**Not tested.** No part of ownmail has run against an Exchange mailbox. Two things to check there: the server does not list `SPECIAL-USE` before sign-in, so folder roles may depend on the folder names in `ownmail/roles.py`; and Exchange can report inexact message sizes, which costs one more request for each affected message. A test needs a mailbox whose organization allows the app, or possibly an Outlook.com account.

TASK-261 (send a password only to its own host) and TASK-262 (no browser consent in an unattended download) cover the same rules for the existing sign-ins.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 `ownmail setup` can set up an IMAP source with a Microsoft sign-in and no password, and saves the sign-in only after the IMAP server accepts it for the configured account
- [ ] #2 ownmail requests only the IMAP scope and `offline_access`, signs in with XOAUTH2, and adds no runtime dependency
- [ ] #3 An expired access token is renewed without a browser, also in a server that runs for days, and a replaced refresh token is saved
- [ ] #4 In an unattended run, a refused renewal ends with the `authentication` reason and opens no browser; a network error keeps the stored token
- [ ] #5 The access token is sent only to Microsoft's IMAP server and the refresh token only to Microsoft's sign-in server, and neither appears in output or logs
- [ ] #6 When the organization requires approval from an administrator, or IMAP is off for the mailbox, setup says so and names the next step
- [ ] #7 Sources that use an IMAP password or the Gmail API work as before
- [ ] #8 First download, later downloads, the Active view and cleanup are checked against a real Exchange mailbox, and the task notes record the result for each
- [ ] #9 docs/setup.md and config.example.yaml describe the setup, including the app registration and the limit for work and school accounts
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
**Closed for now without building, 2027-01-01.** The maintainer has no Exchange or Outlook.com mailbox to test the sign-in with. Reopen this task when one is available. The two choices in the description are still open, and the criteria stay unticked because nothing was built.
<!-- SECTION:NOTES:END -->
