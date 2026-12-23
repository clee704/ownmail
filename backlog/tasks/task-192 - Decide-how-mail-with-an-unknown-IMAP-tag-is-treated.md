---
id: TASK-192
title: Decide how mail with an unknown IMAP tag is treated
status: Done
assignee: []
created_date: '2026-12-23 18:45'
updated_date: '2026-12-23 19:28'
labels:
  - bug
dependencies: []
priority: medium
ordinal: 165000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
With Active downloads on, a filed IMAP message whose keyword ownmail does not know is held: it stays searchable, but it is never archived, and every refresh of that source is reported as incomplete. Confirmed against a real archive with the category tags $purchases and $social, which are not in the IANA keyword registry. TASK-105 fixed the same problem for junk-filter keywords by adding their names. Mail programs also let people make their own tags, so a list of names will never be complete.

Options:

- A (recommended). Treat every keyword without a leading backslash as an ordinary tag, except $SubmitPending, which marks mail that is still being sent. Unknown flags and folder attributes with a backslash stay held. The Gmail API path already treats a user's own labels this way. The risk is that a server which marks unsent mail with a private keyword outside Drafts would have that mail archived early. Server cleanup does not run for IMAP sources, so nothing is deleted on the server.
- B. Add the two names. The next unknown tag causes the same problem again.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Option A or B is chosen by the maintainer
- [x] #2 A filed message with a category tag is archived and its source's refresh completes
- [x] #3 Mail marked $SubmitPending stays Active
- [x] #4 docs/archive.md and docs/philosophy.md describe the chosen rule
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The maintainer chose option A. Only $SubmitPending holds a message by keyword; an unknown flag that starts with a backslash still does. The incremental check no longer searches a folder for each unknown tag. A message held before this change is archived on the next run. Tests that expected an unknown keyword to be held now use an unknown system flag, and one case about a malformed keyword was removed because ownmail no longer puts keywords from the server into a command. The accepted risk is described in docs/archive.md.
<!-- SECTION:NOTES:END -->
