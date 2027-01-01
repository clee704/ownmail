---
id: TASK-244
title: Look for changes every 30 seconds while the message list is visible
status: Done
assignee: []
created_date: '2026-12-31 22:19'
updated_date: '2027-01-01 22:05'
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
- [x] #1 While a message list is visible, each source with Active downloads is checked about every 30 seconds; checks stop when no list is visible
- [x] #2 A check reads no message contents, and a source without changes starts no download
- [x] #3 New mail in Inbox, and mail that leaves Inbox in another mail program, starts a download of that source only, and the open list then updates
- [x] #4 Several tabs or devices share one set of checks, and no check starts while a download runs
- [x] #5 Network errors and rate limits make checks less frequent and do not affect scheduled downloads or other sources
- [x] #6 The time and number of requests of a check without changes are measured for the Gmail API and IMAP and recorded here
- [x] #7 Tests cover changed, unchanged and failed checks for both provider types, and the README describes the behavior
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

Decided by the maintainer on 2026-12-31: one helper process that stays open while a list is visible. It reads the saved sign-ins as downloads do, never opens Google's consent page, and only reports which source changed. Reads on real accounts for timing are approved. No checks run while the schedule is Off (carried over from TASK-243).

Review base: 3b013a7.

Built on branch feat/quick-mail-checks. It goes through a PR because it changes how credentials are read.
- ownmail/inbox_checks.py is the helper process. It signs in with the saved credentials to every source with active_downloads and checks them side by side. DownloadManager asks it for a check every 30 seconds while a list was requested in the last minute, never during a download, and replaces it when the sources or the credential store in config.yaml change.
- Gmail: history.list with all four change types, filtered for Inbox here. The labelId parameter is not documented to report mail that leaves the label. IMAP: STATUS INBOX (MESSAGES UIDNEXT UIDVALIDITY).
- The first check of a source has no position to compare with and counts as a change. The download for an opened list waits up to 10 seconds for that check, so mail that arrives during the download is still found.
- An answer waits up to 5 seconds. The result of a slower source comes with a later answer, so one stalled server does not hold back the others.
- A failing source is tried again after 60 seconds, then twice as long each time up to 15 minutes. A helper that ends or gives no answer for a minute is replaced with the same waits. When its input closes, it ends within about 15 seconds even if a server does not answer: up to 5 for the current answer and 10 for signing out.
- A change stays recorded until a download captures it. If the download fails, is busy or could not list all of Inbox, the source is tried again after 5 minutes, or at once if it changes again. The source that waited longest goes first. When no list is open, the change waits for the schedule.
- A download of one source leaves the schedule as it was.

Known limits:
- Read and starred state are not checked. IMAP mail that is only marked as deleted is not noticed either, because the counts stay the same until it is removed.
- A new helper counts every source as changed, so each is downloaded once, even shortly after a scheduled download. Without this, mail that arrived between that download and the first check would be missed.
- If a full download fails and the retries of the changed sources succeed, the list still shows the failure until the next full download. The report of a full download does not say which source failed, so the failure could belong to another one.
- A check that takes longer than 5 seconds can still be running when a download starts. Criterion 4 said "a check never overlaps a download" and was reworded for this case: ending the check would end the helper, and every source would then be downloaded again.

Measured on real accounts on 2026-12-31, with read-only requests:
- Gmail API, no change: 0.1 to 0.2 seconds, 1 request (history.list, 2 quota units). First check: 0.4 to 0.5 seconds, 2 requests (token renewal and getProfile).
- IMAP, no change: 0.04 to 0.16 seconds, 1 command (STATUS). First check: 0.4 to 1.1 seconds, 3 commands (CAPABILITY, LOGIN, STATUS).
- The helper with all sources: 0.2 seconds without a change, 1.6 seconds for the first check including its start, 86 MB of memory.

Reviewed on 2026-12-31 by gpt-6.3-astra and Fable, which took no part in writing the change. Fixed: a stalled source held back all others; a failed download lost the change that started it; a late answer could start a download after the schedule was turned Off; mail of a finished download stayed hidden while the next one ran; signing in to IMAP failed where the system encoding has no check mark; mail that Gmail lists without labels was ignored; the helper had no time limit for signing out; a changed credential store was not noticed. The PR answers the remaining findings.

The fixes were reviewed again by gpt-6.3-astra. Fixed: a download that could not list Inbox but reported no error lost the change; a source that kept failing and changing held back the others; a slow source was checked only every other time; the helper could sign out of a connection that a check still used; a source removed from config.yaml was tried again and again. Tests that depended on timing no longer do. A last review of these fixes found that excluded folders, which keep every refresh incomplete, would have caused a download every 5 minutes. A failed listing now has its own signal in the progress report. A source name that YAML reads as a number, such as 2024, also works with --source now.

In the Gmail history of real accounts, every deleted message still had its labels, and a few added ones had none. Both count as a possible change when labels are missing.

Changed on 2027-01-01 at the maintainer's request: checks run every 10 seconds instead of 30, and an open list asks the web server every 5 seconds instead of 15. New mail now waits up to 15 seconds before its download starts to show, down from 45. The waits after a failure are unchanged (60 seconds, doubling up to 15 minutes).

IMAP IDLE, where the server reports new mail by itself, was assessed and not chosen:
- It cannot help Gmail API sources. Before sign-in, imap.gmail.com and imap.mailbox.org offer it and imap.mail.me.com does not; iCloud was not checked after sign-in.
- Python's imaplib has it only from 3.14, so the timer would have to stay for older versions.
- The helper would have to report without being asked, also while a download runs, and renew each connection.
- The list must still ask the web server for news, so IDLE alone would have left a wait of up to 15 seconds.
It is worth another look only if 15 seconds is still too slow for an IMAP source.
<!-- SECTION:NOTES:END -->
