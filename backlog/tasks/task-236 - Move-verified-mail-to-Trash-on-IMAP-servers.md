---
id: TASK-236
title: Move verified mail to Trash on IMAP servers
status: In Progress
assignee: []
created_date: '2026-12-31 04:13'
updated_date: '2026-12-31 04:30'
labels:
  - imap
  - cleanup
dependencies:
  - TASK-14.2
references:
  - docs/archive.md
  - docs/philosophy.md
priority: high
type: feature
ordinal: 206000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
cleanup holds all mail from an IMAP source before it connects, so only Gmail API accounts can be cleaned up. The maintainer wants to clean up the other servers too.

Two things keep IMAP held today (docs/archive.md, Provider limits):

- Conversations: IMAP has no account-wide conversation ID, so ownmail cannot prove that a whole conversation is finished.
- Identity: a UID names a message only together with its folder and the folder's UIDVALIDITY. Newer captures record all three and a content hash. Mail saved before that has only the folder and UID.

Conversation rule, chosen by the maintainer on 2026-12-30 (option A): hold a message while any message in Inbox or Drafts is linked to it by Message-ID, In-Reply-To or References. A reply whose mail program dropped those headers is missed. The archived copy is complete either way; the cost of a miss is a gap in that conversation in other mail programs.

Options not chosen: judge each message alone, which removes older parts of conversations that are still open; or keep IMAP held.

The decision covers the code and its PR. Running it on a real account stays a separate step for the maintainer.

Server features, read after sign-in on 2026-12-30: mailbox.org lists MOVE and UIDPLUS. iCloud lists UIDPLUS without MOVE, so it needs UID COPY to Trash, a check of the returned UID, then UID EXPUNGE of that one message. Neither lists OBJECTID. Both mark one folder as Trash.

Trash retention: Apple documents 30 days for iCloud. Some users report that it counts from the date of the message, which would erase old mail soon after the move; this is unconfirmed and must be tested with one message. mailbox.org empties Trash only if automatic deletion is set.

This moves server mail, so it lands through a PR.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The conversation rule chosen by the maintainer is recorded here and in docs/philosophy.md and docs/archive.md
- [ ] #2 A message is moved only after folder, UIDVALIDITY and UID still name it and its full contents match the owned copy
- [ ] #3 Older mail with only a folder and UID can be confirmed by prepare-cleanup, which reads the server and changes only sidecars
- [ ] #4 Mail in Inbox, Drafts, Trash or Spam, with an unknown state, or linked to such Inbox or Drafts mail under the chosen rule is held
- [ ] #5 The move uses UID MOVE, or UID COPY and UID EXPUNGE of the single message when only UIDPLUS is listed; with neither, or without one clear Trash folder, the source is held
- [ ] #6 Tests cover a changed UIDVALIDITY, a reused UID, a message moved to another folder, duplicate Message-IDs, copies in several folders, and a connection lost between copy and expunge
- [ ] #7 Trash retention is documented for iCloud and mailbox.org, including whether iCloud counts from the message date
- [ ] #8 Cleanup stays a preview by default and needs a separate opt-in for each IMAP source
<!-- AC:END -->
