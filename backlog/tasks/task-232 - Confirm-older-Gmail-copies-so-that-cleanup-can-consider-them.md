---
id: TASK-232
title: Confirm older Gmail copies so that cleanup can consider them
status: Done
assignee: []
created_date: '2026-12-30 22:18'
updated_date: '2026-12-30 22:25'
labels:
  - gmail
  - cleanup
dependencies: []
priority: high
type: feature
ordinal: 202000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
ownmail cleanup holds every message saved before captures recorded their own proof (TASK-14.2): the sidecar has labels only, and nothing tells a complete label list from one saved after a failed label request. The hold is permanent, because no command can supply the missing proof. On an archive that began with those versions, cleanup can consider only the newest mail.

Add ownmail prepare-cleanup --source NAME for Gmail API sources. It reads each such message from Gmail again with the existing read-only login. When the account, message ID and contents match the saved file and every label that Gmail reports now is saved locally, it records that proof in the sidecar. Cleanup accepts the proof as it accepts the proof of a new capture, and still makes all of its own server checks for each message.

The saved labels belong to the user (doc-8), so the command never changes them. A message with a label that is only on the server stays held and is reported.

The maintainer asked for this work on 2026-12-30. It changes which messages cleanup may move to Trash, so it lands through a pull request. That request does not cover running the command or cleanup --apply on a real account.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 prepare-cleanup records proof only when the Gmail account, message ID and raw contents match the saved file and the server reports the message as finished mail
- [x] #2 A message with a server label that is missing locally stays held, and the output names the missing labels
- [x] #3 The command changes no .eml file, file name, saved label or database row, and sends Gmail only read requests
- [x] #4 cleanup accepts the proof only while it matches the source, account, message ID and file contents, and still makes every existing server check
- [x] #5 One missing, changed or unreadable message is reported and does not stop the run; a stopped run continues with the messages that have no proof yet
- [x] #6 Rebuild and label changes keep the proof (scan into an empty index: TASK-233)
- [x] #7 Tests cover each case above with synthetic mail, and the README and docs describe the command
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The proof is a separate confirmed entry in the sidecar. A capture entry also fixes the file name, so adding one to an older file would make rebuild reject it.

The command compares labels but never merges them, because the saved labels are the user's (doc-8). A copy that is still in Inbox is not confirmed yet, since its labels can still change.

relabel and the removal of UNREAD labels now keep the other sidecar metadata (sidecar.update_labels). Before, they dropped it, including the capture entry of newer messages, which cleanup then held. A download still writes a new sidecar, so an old proof cannot stay beside newly fetched labels.

As with newer captures, later label changes do not cancel a proof. The docs say so.

The command compares every label, also when exclude_labels or include_labels: false leaves it out of new captures. Otherwise a proof made under such a setting would stay valid after the setting was removed, and the label would go with the server copy.

Reviewed by gpt-6.3-astra, gemini-4-neon-high and Fable. Their findings led to the label rule above, the check that the provider matches the source, the stop when a whole batch fails, the handling of a damaged index entry, the new sidecar for a download, and four new or corrected tests. A second review by Astra and Gemini added the refusal of a provider that reads no labels and closed gaps in three tests. TASK-234 and TASK-235 came from the review and also exist without this change. Astra asked whether Gmail can leave out a label list that is not empty: in a sample of real messages, a second read agreed each time that there were no labels. Not changed: a confirmed sidecar damaged by hand, with a label that is not text, can become valid again after rebuild --sidecars-only.

The command takes no download lock, so a long run does not block scheduled downloads. It reads each local copy again right before it writes. A label edit between that last read and the write could still be lost (TASK-235).

Checked by breaking each new check on purpose: each break makes a test fail. A read-only comparison of a random sample from a real archive confirmed nearly all of it; the rest was absent from the server, not finished, or outside the source's folder. No label was missing locally.
<!-- SECTION:NOTES:END -->
