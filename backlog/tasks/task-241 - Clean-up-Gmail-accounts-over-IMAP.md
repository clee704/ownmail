---
id: TASK-241
title: Clean up Gmail accounts over IMAP
status: Done
assignee: []
created_date: '2026-12-31 20:52'
updated_date: '2027-01-02 07:34'
labels:
  - gmail
  - imap
  - cleanup
dependencies: []
references:
  - 'https://developers.google.com/workspace/gmail/imap/imap-extensions'
  - >-
    https://developers.google.com/workspace/gmail/api/reference/rest/v1/ImapSettings
priority: high
type: feature
ordinal: 211000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Cleanup refuses a Gmail account whose source uses IMAP. Its owner must create a Gmail API project, and even after a switch the mail downloaded over IMAP stays held (TASK-237). The maintainer wants Gmail over IMAP to be supported like other sources.

The two reasons for the refusal in docs/archive.md can be replaced by checks:

- A folder-size limit can hide members of a conversation. The documented limits are 1000, 2000, 5000 and 10000 messages, so an All Mail folder of exactly that size may be cut off.
- The account's expunge setting decides what happens to a message that is marked as deleted and expunged. A move to Trash with UID MOVE uses neither step.

Options:

1. Gmail's own conversation IDs (recommended). Work only in All Mail. Search it by X-GM-THRID, then read flags and labels of every member. Hold the message while a member is in Inbox, is a draft or has an unknown state. This is the rule of the Gmail API path. It needs a Gmail branch in imap_cleanup.py with its own tests.
2. The Message-ID, In-Reply-To and References rule of other IMAP servers. Less new code, but it misses replies without these headers, which Gmail's IDs do not depend on. It still needs the All Mail and size checks.
3. Keep the refusal. No new risk, but the owner must use the Gmail API and needs TASK-237.

Checked with a read-only sign-in to a real Gmail account: the server lists X-GM-EXT-1, MOVE, UIDPLUS and SPECIAL-USE, marks one All Mail and one Trash folder, and finds a message in All Mail by its X-GM-THRID.

Not checked: a conversation with several members, the label Gmail reports for a draft, and what UID MOVE to Trash does to the other labels of a message. Google does not document the last one. It needs one real message, which the maintainer must approve.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The maintainer has chosen an option, and the choice is recorded here
- [x] #2 One approved message moved with UID MOVE to Gmail Trash is gone from All Mail and Inbox, is present in Trash with the same X-GM-MSGID, and the result is recorded without account details
- [x] #3 A message is held while any member of its Gmail conversation is in Inbox, is a draft, is scheduled or has an unknown label, and is released when only Sent and filed members remain
- [x] #4 Cleanup holds everything with a reason when All Mail is not shown in IMAP or its size equals a documented folder-size limit
- [x] #5 Gmail cleanup never sets the Deleted flag and never expunges
- [x] #6 Mail saved earlier under a label folder is matched to its All Mail copy by X-GM-MSGID and full contents, or stays held with a reason
- [x] #7 Preview changes nothing, and apply needs allow_cleanup on the source
- [x] #8 README, docs/archive.md and docs/philosophy.md no longer say that Gmail over IMAP is refused
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decision: option 1. The maintainer asked for Gmail over IMAP to be supported and gave the go-ahead after the options were laid out with option 1 recommended (2026-12-31).

How it works (ownmail/providers/gmail_imap_cleanup.py): only the All Mail copy is checked and moved. Before every message, all members of the X-GM-THRID conversation are read. The message is held if a member is Active, marked as deleted, or has an unknown label or flag, if Gmail's own search finds a member with in:inbox, in:drafts, in:scheduled or in:snoozed, or if Inbox, Drafts or a Scheduled folder shows one. The move is one UID MOVE, and the result is read back by X-GM-MSGID in Trash and All Mail.

Decision for AC 6: a copy saved from a label folder stays held. Matching it to All Mail would need a new saved identity, and All Mail is shown by default.

Checked read-only against a real Gmail account with a temporary archive:
- prepare-cleanup confirmed all recent messages, and a preview found them eligible. New downloads needed no confirmation.
- Every Inbox message that was tried was held, and so was an ID from a label folder.
- Only EXAMINE, SEARCH and FETCH were sent. A preview took about 1.3 seconds per message.
- X-GM-MSGID finds a message in Trash.

Independent reviews by GPT-6.3 Astra, Claude Fable and Gemini 4 Neon. Changed after them:
- A search result with a warning from the server is refused. The first version checked for the warning in a way that never worked on a real connection. The same fault was in the cleanup of other servers, see TASK-236.
- A member in All Mail that is marked as deleted holds the conversation. Before, it was ignored, also when it had an unknown flag.
- A limit size is accepted only when All Mail had the same size or one message more when it was last opened. Before, a limit that the owner turned on during a run could pass.
- "Gmail did not move the message" is reported only if All Mail still has the original UID. A message that another client moved back stops the run.
- The docs said that the message ID is compared again before the move, and that a run stops for a hidden All Mail or a limit size. The first is wrong, and the second is true only at the start; later messages are held.

Not changed:
- The message ID is not compared again just before the move. UIDVALIDITY is checked, and a UID names the same message for as long as it stays the same.
- A flag update that arrives together with the last label check is not used. A change can always arrive between that check and the move.
- A Gmail proof that was edited by hand into the sidecar of another server's message shows the message as ready in the preview, but it is then held.

Open:
- AC 3 is covered by tests, and the Inbox and filed cases were seen on the real account. The account had no draft, scheduled or Sent message, so what Gmail reports for those is unverified. A draft is caught by its flag, its label, Gmail's search or the Drafts folder. Scheduled mail is caught only by Gmail's search or a Scheduled folder.

AC 2, one message approved by the maintainer (2026-12-31): before the move it was in All Mail and in no other folder that was checked. After one UID MOVE it is gone from All Mail and is in Trash with the same X-GM-MSGID and contents. ownmail reported it as trashed. A separate read-only connection confirmed the result. The message kept its Important label in Trash. It had no owner label, so what happens to those is still unknown.
First full run on a real Gmail account over IMAP, approved by the maintainer (2026-12-31): it finished without errors. A separate read-only connection compared all folders before and after the run by X-GM-MSGID. Every message reported as trashed is in Trash with the archived contents and gone from All Mail, no other message left a folder, and the local files are unchanged. The only message that was held is the one from the test move, which was already in Trash. The account had no draft, scheduled or Sent message in this run either, so AC 3 stays open.
AC 3 on a real account, approved by the maintainer (2027-01-01): three test messages were archived and filed, and only previews were run.
- A follow-up in Inbox, a draft reply and a reply set with Schedule send each held their conversation, with the reason for an unfinished member.
- Each message was eligible in the next preview after the follow-up was archived, the draft deleted, or the scheduled send cancelled and its draft discarded. A Sent reply in the conversation did not hold it.
- Gmail showed the draft in Drafts with the Draft flag and no label. It showed the scheduled reply only in All Mail, without a label, a special flag or a Scheduled folder, so only the search with in:scheduled held it.
- An unknown label or flag is covered by tests only. Snoozed mail was not tried.
- The download has no such search for scheduled mail, see TASK-290.

<!-- SECTION:NOTES:END -->
