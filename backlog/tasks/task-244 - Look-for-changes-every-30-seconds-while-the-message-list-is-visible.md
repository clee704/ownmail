---
id: TASK-244
title: Look for changes every 30 seconds while the message list is visible
status: To Do
assignee: []
created_date: '2026-12-31 22:19'
labels:
  - web
  - downloads
  - gmail
  - imap
dependencies:
  - TASK-243
references:
  - ownmail/downloads.py
  - ownmail/providers/gmail.py
  - ownmail/providers/live_imap.py
  - 'https://developers.google.com/workspace/gmail/api/guides/push'
  - 'https://www.rfc-editor.org/rfc/rfc2177'
priority: medium
type: feature
ordinal: 214000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
With TASK-243, the message list is current when it is opened, but mail that arrives while it stays open still waits for the next scheduled download. A full download is too slow to repeat every 30 seconds: on a real archive with several accounts, a run that found nothing new took more than 15 seconds.

While the list is visible, ask each account only whether anything changed since the last check, and download only the accounts that changed. Keep the saved schedule when no list is visible. A check that misses a change delays it until the next scheduled download.

Out of scope:
- IMAP IDLE, where the server reports changes over an open connection. Consider it if these checks are still too slow. Python's imaplib supports it from 3.14; ownmail supports 3.10.
- Gmail push notifications. They need a Google Cloud Pub/Sub topic and more permissions, and Google still advises polling as a fallback.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 While a message list is visible, each source with Active downloads is checked about every 30 seconds; checks stop when no list is visible
- [ ] #2 A check reads no message contents, and a source without changes starts no download
- [ ] #3 New mail in Inbox, and mail that leaves Inbox in another mail program, starts a download of that source only, and the open list then updates
- [ ] #4 Several tabs or devices share one set of checks, and a check never overlaps a download
- [ ] #5 Network errors and rate limits make checks less frequent and do not affect scheduled downloads or other sources
- [ ] #6 The time and number of requests of a check without changes are measured for the Gmail API and IMAP and recorded here
- [ ] #7 Tests cover changed, unchanged and failed checks for both provider types, and the README describes the behavior
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decision needed before starting: where the check runs. Today only the download subprocess reads mail credentials; the web server does not.
- Recommended: one subprocess that stays open while a list is visible. It signs in once, and credentials stay out of the web server.
- A new subprocess for each check is simpler, but it starts Python and signs in every 30 seconds.
- A check inside the web server is the fastest, but the server would then hold mail credentials.
A change in how credentials are read needs the maintainer's approval and a PR (AGENTS.md).

Points to handle:
- The Gmail history request now asks for messageAdded only, so it does not report mail that leaves Inbox. A check must also ask for label changes and deletions.
- The saved capture position stays in place when a run is incomplete. A check that compares with it would report changes every time, so it needs its own position.
- For IMAP, the message count and next UID of Inbox show most arrivals and removals. Not checked: which servers also report flag changes this way (CONDSTORE).
<!-- SECTION:NOTES:END -->
