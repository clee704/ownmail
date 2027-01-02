---
id: TASK-262
title: >-
  Keep an unattended download from waiting on browser consent, and check which
  account signed in
status: Done
assignee: []
created_date: '2027-01-01 17:47'
updated_date: '2027-01-02 05:48'
labels:
  - security
  - gmail
  - downloads
dependencies: []
priority: low
type: bug
ordinal: 230000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the security audit of 2027-01-01 (secrets 4, 5). Needs sign-off from the maintainer because it changes the Gmail sign-in flow, and it lands through a pull request.

When a token renewal fails for any reason, also a network error, the Gmail provider discards the token and starts browser consent (`ownmail/providers/gmail.py:324-326`). `run_local_server` is called without a time limit (`ownmail/providers/gmail.py:379-381`). A download started by `serve` or by a schedule then waits for a browser that nobody sees, and it holds the download lock, so later downloads report that one is already running. The endless wait is library behavior that the reviewer did not run.

The same lines save the token under the configured account straight after the flow. Nothing compares the account that signed in with the configured one, although the cleanup sign-in does. A wrong choice in the browser files the mail of one account under the name of another.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Without a terminal, a failed token renewal ends the download with the `authentication` reason and opens no browser consent
- [x] #2 A network error during renewal is reported as a network error, and the stored token stays
- [x] #3 The consent flow ends after a stated time
- [x] #4 A sign-in by an account other than the configured one is refused, and its token is not saved
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The maintainer approved this change of the sign-in flow on 2027-01-01.

- Consent opens only when standard input is a terminal, the same rule as the passphrase prompt (`at_terminal` in `ownmail/terminal.py`). `serve` starts downloads with no input, so they never open a browser.
- A network error, or a server error that google-auth marks as retryable, raises `ConnectionLost`, which the reader reports as `network`. A stored token has no expiry, so the first request of a run is the check of the account, and an expired token is renewed inside it. A failed name lookup, a broken answer, and status 429 or 5xx from that request count as `network` too.
- Consent ends after 5 minutes, as the cleanup sign-in does. google-auth-oauthlib 1.2.4 raises a bare AttributeError at the limit; ownmail replaces it with a message that gives the next step.
- After consent, ownmail asks Gmail for the address and compares it without regard to case, with the function that cleanup uses. If the address differs or cannot be read, the token is not saved.
- A token saved before this change is not compared with the configured account.
- Tests use fakes. Nobody has run the flow against Google.

Review fixes:

- google-auth raises the same error for a gateway page as for a refused token, so ownmail asks for a new sign-in only when the answer names an OAuth error. Two cases carry no answer and are recognized by their text: a token without a refresh token, and an account whose organization requires a new sign-in.
- Error text from the token server is never shown, also not with `--verbose`, because it can hold a token.
- A refused sign-in names the address that Gmail shows.
- The 5 minutes cover the wait for the browser to connect. A browser that connects and sends nothing can hold the sign-in longer; the person at the terminal can press Ctrl-C.

Second review: the server marks the downloads that it starts with OWNMAIL_UNATTENDED, because on Windows an empty input can report that it is a terminal. Only the token errors of RFC 6749 and two that Google documents (admin_policy_enforced, deleted_client) count as a rejected token. Any other error code, and a renewal or account check whose answer has the wrong form, is a lost connection and the token stays. A failed exchange of the browser code no longer shows the text of the token server. A stored token is not compared with the configured address. Not confirmed: that an empty input passes for a terminal on Windows (simulated in a test), and that Google sends those two codes on a renewal. A download that Windows Task Scheduler starts has no mark.
<!-- SECTION:NOTES:END -->
