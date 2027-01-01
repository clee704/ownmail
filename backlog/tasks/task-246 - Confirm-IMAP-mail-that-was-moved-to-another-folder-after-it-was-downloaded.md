---
id: TASK-246
title: Confirm IMAP mail that was moved to another folder after it was downloaded
status: Done
assignee: []
created_date: '2027-01-01 00:16'
updated_date: '2027-01-01 06:58'
labels:
  - imap
  - cleanup
dependencies: []
priority: medium
type: enhancement
ordinal: 216000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An archived IMAP message is named by the folder and UID it had when it was downloaded. When the owner later moves it, for example from Inbox to an archive folder, or renames the folder, that name no longer finds it. prepare-cleanup reports it as absent, and cleanup never moves it, although the server still has the same message. docs/archive.md lists this as a limit.

Confirmed against a real archive after the first full cleanup run in TASK-236: apart from a few messages linked to Inbox or Drafts, every archived message that stayed on the server was of this kind, and its full contents in the new folder equal the archived file.

To settle before building it:

- How to find the new place. The full contents have to match, so a cheap search, such as by Message-ID, can only suggest messages to read. The archived copies that downloads record in sync_state can help, but the archive above had none.
- Labels. The sidecar has the old folder as its label, and prepare-cleanup holds a message that has a label only on the server, because the owned labels belong to the user. A moved message always has one.
- Where the new folder, UIDVALIDITY and UID are kept. They have to be in the sidecar, so that they survive a rebuild of the index.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 prepare-cleanup confirms a moved message when exactly one server message outside Trash and Junk has the same full contents
- [x] #2 A message with no such copy, with several, or with a folder that cannot be read stays held with a reason that says which
- [x] #3 Cleanup checks the new place as it checks any other, including the links to Inbox and Drafts
- [x] #4 The owned labels do not change without the user's decision
- [x] #5 The new place survives a rebuild of the index from the files
- [x] #6 docs/archive.md describes what is still not found
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
**Labels (decided by the user):** the archived labels stay exactly as they are. An archived message is not updated from the server, so a move there only tells ownmail where the copy is now. The new folder is reported and never added, and there is no option to add it. An older copy still needs the folder it was saved from as a label.

**Finding the new place:** the search lists a few headers (Message-ID, References, In-Reply-To, Date) of all folders once per run, except Trash, Junk and folders that only show other mail. They only narrow down what to read; the SHA-256 of the full contents decides. Date is in the list because reports that mail servers send can have no Message-ID.

**Where it is kept:** in the `confirmed` entry of the sidecar, with the ID from the download as `moved_from`. Older copies, newer captures and messages confirmed before are all followed, also when they move again. An index made from the files finds the new place of a capture, and `ownmail rebuild` keeps that of an older copy. An older copy that is scanned into an empty database has lost its server ID in any case, which is TASK-233.

**Gmail over IMAP is left out:** its messages stay in All Mail when their labels change.

**A proven message that is nowhere else counts as ready,** because cleanup itself moves messages to Trash. A copy in another folder becomes the new place once the original is gone, so a message restored from Trash can be confirmed and moved again. docs/archive.md says so.

**A folder that cannot be searched completely is an error at the end of the run.** A proven message that is nowhere else is no news, so without the error a moved one could be missed without a word. "Completely" means that the folder list has no warning, the search result has as many messages as the folder, and no message was erased in between. If a folder fails, all folders are listed once more, because a message can move from the failed folder to one that was listed before it.

**exclude_folders** applies to a moved message in prepare-cleanup and again in cleanup. The commands did not pass this setting to the connection before; they do now, and messages linked to mail in an excluded folder are still held.

**The first three reviews** found the points above, and also: a message that left its folder between the listing and the reading was taken for a missing one; an answer without all requested headers was accepted; a damaged capture ID stopped the whole run; a full batch of proofs that could not be saved did not stop it. All are fixed, each with a test that fails without the fix.

**A fourth review** of those fixes found more, also fixed with tests: trying only the failed folder again could hide a second copy; a header answer with only part of the headers, or with a warning, was accepted; a full batch of messages that the server could not return did not stop the run; a refused folder list stopped the command without a summary; a capture whose two IDs differ was accepted; equal messages were kept in memory once each. A last check of these fixes found two more: the error for a message that could not be read kept the contents of its batch in memory, and a run that stopped early did not name the folders it could not search.

**Findings that were left, with the reason:**

- A second copy that appears or moves while the run is going on can be missed. The other copy stays on the server, so no mail is lost.
- Mail that arrives in Inbox while cleanup reads the headers there is not seen for the message being checked. Any check has such a moment.
- A folder that is made again during the run, with the same message in it, is accepted. The contents and the new UIDVALIDITY are checked.
- A message that never left the folder it was downloaded from is not held by `exclude_folders`, as before. One that was moved away and back is, because it has a new UID. docs/archive.md says so.
- One malformed message makes its batch fail, as in the rest of cleanup. It is now reported.

**Left as it is:** a folder that only has the name All Mail, without the mark from the server, is searched, and a message there can be confirmed, but cleanup holds it as before. A sidecar edited by hand to name another message with the same contents is accepted, because the contents are still checked. TASK-247 has rare server answers, TASK-248 folder names that `exclude_folders` does not match, and TASK-249 messages that the server cuts short. All existed before this change.

**Checked against real archives, read-only, with the sidecar writes replaced by a record:** on one server the run would confirm every moved message, and a separate comparison by size and contents found the same messages. On a second server, where nothing had moved, it would confirm none. No sidecar changed. A real cleanup of a moved message has not been done.

**First real cleanup of moved messages (2026-12-31), approved by the maintainer:** prepare-cleanup confirmed every moved message that was left on the server, and changed only the proof in their sidecars. The preview found all of them ready. One was moved to Trash and checked first, then the others. A separate read-only connection confirmed each time that every message is in Trash with the archived contents and gone from its folder, and that no other message left a folder.
<!-- SECTION:NOTES:END -->
