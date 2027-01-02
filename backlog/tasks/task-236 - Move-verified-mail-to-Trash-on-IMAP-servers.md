---
id: TASK-236
title: Move verified mail to Trash on IMAP servers
status: Done
assignee: []
created_date: '2026-12-31 04:13'
updated_date: '2027-01-02 08:10'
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
- [x] #1 The conversation rule chosen by the maintainer is recorded here and in docs/philosophy.md and docs/archive.md
- [x] #2 A message is moved only after folder, UIDVALIDITY and UID still name it and its full contents match the owned copy
- [x] #3 Older mail with only a folder and UID can be confirmed by prepare-cleanup, which reads the server and changes only sidecars
- [x] #4 Mail in Inbox, Drafts, Trash or Spam, with an unknown state, or linked to such Inbox or Drafts mail under the chosen rule is held
- [x] #5 The move uses UID MOVE, or UID COPY and UID EXPUNGE of the single message when the server does not list MOVE; without UIDPLUS, or without one clear Trash folder, the source is held
- [x] #6 Tests cover a changed UIDVALIDITY, a reused UID, a message moved to another folder, duplicate Message-IDs, copies in several folders, and a connection lost between copy and expunge
- [x] #7 Trash retention is documented for iCloud and mailbox.org, including whether iCloud counts from the message date
- [x] #8 Cleanup stays a preview by default and needs a separate opt-in for each IMAP source
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The provider reports the identifiers of all Inbox and Drafts mail, and the archive index completes the links between them. The index can only add a hold.

Apply is allowed per source with allow_cleanup: true. An IMAP password already allows changes, so a second credential would add nothing.

Tested against an in-memory IMAP server and a TLS test server before the merge. The first real move is described below.

Open: whether iCloud counts its 30 days from the message date (criterion 7). docs/archive.md says that this is unverified. One message was moved on 2026-12-31 and must be looked at again later.

Three model reviews found that the first version could report a move that did not happen, could fill Trash with copies when a server refuses the next step, and could miss links through mail that was not indexed yet. The server must now confirm each move, a refusal after a copy stops the run, an indexed message without thread inputs holds everything, and a folder list without Inbox or Drafts stops the run.

Review findings that were not followed, with the reason:

- Read the contents a second time in the writable session. A UID keeps naming the same message while the UIDVALIDITY is the same, the contents were compared moments earlier, and a gap before the move would remain.
- Repeat the check of the archived file between opening the folder and the move, or the flags between copy and delete. This narrows the gap by one or two requests and cannot close it. docs/archive.md says that each check is an observation and not a lock.
- Compare the UIDVALIDITY that downloads recorded for short IDs. prepare-cleanup compares the full contents, so a wrong UID cannot be confirmed.
- Follow links through mail that is not archived. docs/archive.md lists this limit.

The review also led to TASK-239.

A second review of the fixes led to requiring UIDPLUS also when the server lists MOVE. Without it, the only proof of a move is an EXPUNGE response, which the server also sends when another client erases the message.

Findings of the second review that were not followed, with the reason:

- Accept weaker proof from a server that lists UIDPLUS but does not report where a message went. That would bring back reports of moves that did not happen. Such a move counts as an error, and docs/archive.md says so.
- Handle servers with contradictory folder attributes, such as \Trash with \All, or \Drafts with \Junk. No such server is known.
- Hold the message when the identical saved copy has a local ID. The contents must match byte for byte, so that copy replaces the server's.
- Avoid the short hold when another client erases a message during the Inbox or Drafts search. The next candidate reads the folder again.

The second review also led to TASK-240.

A third review, of those fixes only, found four cases where a server's warning or partial answer was not noticed: headers sent as NIL, mail erased during the Inbox search, a refused MOVE that reports a copy, and a final check that fails after a copy. The first two now hold the message and the last two stop the run.

The Gemini review of TASK-241 found that the check for a server's warning after a search never worked on a real connection: imaplib's response("NO") always returns nothing, and the test server in memory did not behave like that. Every search that cleanup relies on now refuses a result with such a warning, and a test runs the check over a real connection. Downloads still accept the warning, because a server can send it for another reason, such as a nearly full account.

GPT-6.3 Astra reviewed that fix. Changed after it, on master:

- The folder is opened again before the complete read that follows a refused search. Without this, a flag update that arrived during the search looked like a second row of the message, and the message was held for no reason.
- The reason now says that the server gave a warning, so an owner can see that the cause may be something else, such as a nearly full account.
- The tests now put a warning on each of the two draft searches separately. Before, one of them could lose its check without a failing test.

Not changed: prepare-cleanup and the reading of the candidate itself still accept a search with a warning. A message that is missed there is reported as absent and stays on the server. On Gmail, a missed Scheduled folder can let prepare-cleanup confirm a scheduled message, but that only records that the contents match. Cleanup checks the conversation again, and refuses a search with a warning, before it moves anything.

First move on a real iCloud account, one message approved by the maintainer (2026-12-31): the message left its folder, and Trash has one copy with the same contents and the original date. The run still reported "it can still be in its folder" and stopped.

Cause: iCloud sends no SEARCH line when a search finds nothing, and ownmail took that for a lost answer. Every run on such a server would have stopped after its first move, and a message that was gone was reported as an error. Now ownmail asks again for a count (ESEARCH, RFC 4731) and accepts only one answer that has the tag of that request and says zero. A server that sends neither still stops the run.

Checked read-only against the real iCloud account after the fix: the moved message is reported as absent, its removal from the folder is confirmed, and messages that are still there are found.

GPT-6.3 Astra reviewed the fix twice. After the first review, the count must carry the tag of its request and be the only answer. Not changed after the second: a folder that was empty when it was opened still needs no count. A message would have to arrive in the same moment in which the server also loses an answer. Older findings about the live view are in TASK-245.

Criterion 7 is still open. The moved message is much older than 30 days, so if it is still in Trash some days after the move, iCloud does not count from the message date.

Second move on the real iCloud account, with the fix, one message approved by the maintainer (2026-12-31): cleanup reported it as trashed. It is gone from its folder, and Trash has one copy with the same contents and the original date. The same run went on to the message of the first move and reported it as absent, so a run no longer stops after a move. A separate read-only connection confirmed both. Trash now has two messages for the check of criterion 7, both much older than 30 days.

First move on a real mailbox.org account, one message approved by the maintainer (2026-12-31): this server lists MOVE, so cleanup used UID MOVE and reported the message as trashed. It is gone from its folder, and Trash has one copy with the same contents and the original date. A second pass over the same message in that run reported it as absent. A separate read-only connection confirmed the result. Both ways to move a message have now worked on a real server.

First full run on a real mailbox.org account, approved by the maintainer (2026-12-31): it finished without errors. A separate read-only connection then compared the folders before and after the run. Every message reported as trashed is in Trash with the archived contents and gone from its folder, no other message left a folder, and the local files are unchanged.

Every archived message that stayed had a reason in the output. A few were linked to a message in Inbox or Drafts. The others are now in another folder than the one they were downloaded from, so prepare-cleanup could not confirm them. docs/archive.md lists this as a limit, and TASK-246 is about removing it.
Trash after the first full run on mailbox.org (2026-12-31): about two hours later, a part of the moved messages was no longer in Trash. All of these were from before the current month, and newer messages that were moved in the same part of the run were still there. What erased them is unknown; it can be a setting of the server or a mail program. So Trash can lose older mail soon after a cleanup, and the time does not always count from the move. Each of these messages had been compared with its archived copy after the run. Criterion 7 stays open.

Later look at Trash on mailbox.org (2026-12-31, about seven hours after the full run): by now every moved message with a date more than about a month in the past is gone from Trash, and every newer one is still there, without an exception on either side. So the time in Trash counts from the message date in this account. What erases them, a setting of the server or a mail program, is unknown. docs/archive.md now says this.

iCloud on the same day, about eight hours after the two test moves: both messages are still in Trash, although they are years old. Too early for criterion 7; look again from 2027-01-02.

iCloud Trash on 2027-01-02, about 33 hours after the two test moves, read-only: both messages are still there with the archived contents, although they are from 2012 and 2013. So iCloud did not erase them by their own date, and docs/archive.md now says this. That it erases them 30 days after the move is Apple's statement and was not tested. This settles criterion 7.
<!-- SECTION:NOTES:END -->
