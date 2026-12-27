---
id: TASK-221
title: Keep IMAP IDs right after a folder rebuild when the server is vague
status: Done
assignee: []
created_date: '2026-12-26 09:17'
updated_date: '2026-12-27 01:10'
labels:
  - imap
dependencies: []
priority: medium
ordinal: 192000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the TASK-204 review by reading the code. After an IMAP folder is rebuilt, sync-check compares the new IDs with the old ones in the archive and lists archived messages as missing. A server that leaves out UIDVALIDITY on the run after a rebuild gets short IDs again, so new mail with a reused UID looks archived and is skipped. The second case is older than TASK-204.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 sync-check does not report an archived message as missing only because its folder was rebuilt
- [x] #2 New mail is downloaded when a rebuilt folder reports no UIDVALIDITY, or the run says that it could not check
- [x] #3 Tests cover both cases with a fake server
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Only an equal content hash proves that mail is archived. Each message in a rebuilt folder, and each listed copy of it in another folder, is downloaded and compared by its hash. A comparison without the delivery headers was tried and removed: it skipped new mail for good when only a header such as Reply-To differed.

If a folder had a UIDVALIDITY before and the server now sends none, or sends another one later in the same run, the run archives nothing under the IDs of that folder, says so, and counts an error. This is decided at the end of the scan, so the order of the folders does not matter. If another folder has a copy of a message, that copy is downloaded. The stored position stays, so the next run lists the same mail again. A server that never sent a UIDVALIDITY is not affected. An excluded folder without one causes no error, and its IDs identify no message, also not for relabel.

A folder counts as rebuilt while its UIDVALIDITY differs from the one of the last finished sync. A missing UIDVALIDITY never replaces a known one in the stored position. A position that an earlier version stored without one is compared with the first known one.

sync-check counts each message once, in any folder order. A message is neither missing nor deleted while the scan recognizes a copy of it under an ID that the archive knows. It reads an archived file only if a folder of the message or of its recorded copies was rebuilt or could not be checked, and compares its headers and size with the server. It reads none for Gmail over IMAP, whose scan has no headers of All Mail; that mail is listed under "In rebuilt folders". IDs such as local:<...> and live:... are not taken for folder names.

Limits:
- While a folder is rebuilt or cannot be checked, a copy with other delivery headers can be archived as a second message.
- Outside rebuilt folders, two different messages with the same Message-ID, sender headers and size in two folders still count as one, as before this task. sync-check and the labels treat them as one everywhere.
- The same holds within one folder when a run repeats because the last one kept its position after an error.
- After reset-sync, a folder that was ever rebuilt counts as rebuilt until the next finished sync.
- If a UIDVALIDITY is missing for some runs and then returns with the old value, the folder is accepted as unchanged.
- If a folder gets a new UIDVALIDITY and later its first known one again, which IMAP forbids, new mail with a reused UID is skipped, as before this task.
- If a server stops sending UIDVALIDITY for good, the folder is never downloaded again and each run reports an error. Each run reads the headers in that folder again.
- sync-check can list archived mail as deleted if its folder was rebuilt, it is now excluded from download, and it has no Message-ID or is in Gmail's All Mail.
- Until a download matches a rebuilt folder or a folder that could not be checked, the sync-check counts can still be wrong for a message that has copies in several folders. Known cases: a copy without a Message-ID in the rebuilt folder while another copy is unchanged; a copy with other delivery headers beside a folder without a UIDVALIDITY; an excluded folder without a UIDVALIDITY. This affects only the report. The download still compares hashes.
- A folder whose SEARCH fails counts as empty, as before this task (TASK-229).

Tested with a fake server only.
<!-- SECTION:NOTES:END -->
