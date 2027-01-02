---
id: TASK-237
title: Confirm Gmail copies that were downloaded over IMAP
status: Done
assignee: []
created_date: '2026-12-31 04:13'
updated_date: '2027-01-02 04:56'
labels:
  - gmail
  - imap
  - cleanup
dependencies:
  - TASK-232
priority: low
type: enhancement
ordinal: 207000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Mail downloaded from Gmail over IMAP is stored under its folder and UID. If the account is switched to the Gmail API, prepare-cleanup holds that mail because it has no Gmail ID, although Gmail API cleanup would otherwise apply, with its full conversation check.

prepare-cleanup could find the Gmail ID by Message-ID, compare the full contents, and record the ID in the sidecar's proof.

Not checked: whether the Gmail API and Gmail IMAP return the same bytes for a message. If they differ, the content comparison fails and this approach does not work.

Found by reading ownmail/cleanup_verify.py and ownmail/archive.py while answering how cleanup treats IMAP mail; not reproduced.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The Gmail API and Gmail IMAP contents of the same messages are compared, and the result is recorded here
- [ ] #2 After a source is switched to the Gmail API, prepare-cleanup confirms a message stored under a folder and UID when exactly one Gmail message has the same contents
- [ ] #3 Mail with no match, several matches or different contents stays held with a reason
- [ ] #4 The documentation says how to switch a Gmail account from IMAP to the Gmail API without archiving its mail twice
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Open question before starting: is this still needed? TASK-241 lets a Gmail account stay on IMAP and be cleaned up there. This task then helps only someone who switches the account to the Gmail API anyway.

AC 1 needs one account that is signed in both ways, because the comparison reads the same messages through the Gmail API and IMAP.

**Closed without building, 2027-01-01.** The maintainer decided that this is not needed: TASK-241 cleans up a Gmail account that stays on IMAP. The criteria stay unticked because nothing was built.
<!-- SECTION:NOTES:END -->
